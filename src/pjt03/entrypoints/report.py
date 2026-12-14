"""Read-only blinded observation report CLI entrypoint for Dec 14-27, 2026 JST."""

import argparse
import contextlib
import hmac
import json
import logging
import os
import re
import stat
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.collection.report import SUMMARY_STATUSES, build_observation_report
from pjt03.common.clock import Clock, utc
from pjt03.common.config import ConfigError, Settings, digest
from pjt03.entrypoints import collect

ACCOUNT_ID_RE = re.compile(r"^[0-9]{12}$", re.ASCII)
SAFE_STS_HOSTS = frozenset({f"sts.{collect.COURSE_REGION}.amazonaws.com", "sts.amazonaws.com"})
SAFE_FAILURE_REASONS = frozenset(
    {
        "INVALID_ARGS",
        "CONFIG_INVALID",
        "PURPOSE_DENIED",
        "ACCOUNT_MISMATCH",
        "STORE_CONFLICT",
        "AWS_ERROR",
        "OUTPUT_ERROR",
        "UNEXPECTED",
    }
)
SAFE_SUMMARY_INT_KEYS = (
    "before_activation",
    "due",
    "done",
    "unstarted",
    "missed",
    "pending",
    "open_gaps",
    "not_due",
    "not_active",
)

logging.getLogger(__name__).setLevel(logging.INFO)


class _BlindedArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise ConfigError("INVALID_ARGS")


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _boto_config() -> Config:
    return Config(
        retries={"total_max_attempts": 1},
        proxies={},
        connect_timeout=2,
        read_timeout=5,
        ignore_configured_endpoint_urls=True,
    )


def _valid_sts_endpoint(endpoint_url: object) -> bool:
    if not isinstance(endpoint_url, str) or not endpoint_url:
        return False
    try:
        parsed = urlsplit(endpoint_url)
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and parsed.port in (None, 443)
        and parsed.hostname in SAFE_STS_HOSTS
    )


def _diagnose(exc: Exception) -> None:
    """Log only the last pjt03 frame and error class name, never messages or secrets."""
    location = {"module": __name__, "function": "main", "line": 0}
    tb = exc.__traceback__
    while tb is not None:
        module = tb.tb_frame.f_globals.get("__name__", "")
        name = tb.tb_frame.f_code.co_name
        if (
            module.startswith("pjt03.")
            and all(part.isidentifier() for part in module.split("."))
            and name.isidentifier()
        ):
            location = {"module": module, "function": name, "line": tb.tb_lineno}
        tb = tb.tb_next
    cls = type(exc)
    kind = (
        cls.__name__
        if cls.__module__.split(".")[0] in {"builtins", "pjt03", "botocore", "ssl", "socket"}
        and cls.__name__.isidentifier()
        else "Exception"
    )
    logging.getLogger(__name__).error(
        json.dumps({"reason": "UNEXPECTED", "error_type": kind, **location}, sort_keys=True)
    )


def _log_summary(status: str, reason: str, summary: Mapping[str, Any] | None = None) -> None:
    entry: dict[str, Any] = {
        "status": status if status in ("DONE", "FAILED") else "FAILED",
        "reason": reason if reason in (SAFE_FAILURE_REASONS | {"OK"}) else "UNEXPECTED",
    }
    if isinstance(summary, Mapping):
        obs_status = summary.get("status")
        if isinstance(obs_status, str) and obs_status in SUMMARY_STATUSES:
            entry["observation_status"] = obs_status
        for key in SAFE_SUMMARY_INT_KEYS:
            val = summary.get(key)
            if type(val) is int and val >= 0:
                entry[key] = val
    logger = logging.getLogger(__name__)
    payload = json.dumps(entry, sort_keys=True, separators=(",", ":"))
    if entry["status"] == "DONE":
        logger.info(payload)
    else:
        logger.warning(payload)


def _load_manifest(manifest_arg: object) -> tuple[Any, Any, int]:
    if not isinstance(manifest_arg, str) or not manifest_arg or "\x00" in manifest_arg:
        raise ConfigError("CONFIG_INVALID")
    path = Path(manifest_arg)
    if not path.is_absolute() or path.is_symlink():
        raise ConfigError("CONFIG_INVALID")
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise ConfigError("CONFIG_INVALID") from None
    try:
        st = os.fstat(fd)
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_size <= 0
            or st.st_size > collect.MAX_MANIFEST_BYTES
        ):
            raise ConfigError("CONFIG_INVALID")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw_bytes = handle.read(collect.MAX_MANIFEST_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if not raw_bytes or len(raw_bytes) > collect.MAX_MANIFEST_BYTES:
        raise ConfigError("CONFIG_INVALID")
    try:
        raw_manifest = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigError("CONFIG_INVALID") from None
    src, _policy_id, activated_at, probe_wait = collect._parse_manifest(
        raw_manifest, digest(raw_manifest.encode())
    )
    return src, activated_at, probe_wait


def _validate_output_target(output_arg: object, repo_root: Path) -> tuple[Path, Path]:
    if (
        not isinstance(output_arg, str)
        or not output_arg
        or "\x00" in output_arg
        or output_arg.endswith(("/", os.sep))
    ):
        raise ConfigError("CONFIG_INVALID")
    target = Path(output_arg)
    if target.is_symlink():
        raise ConfigError("PURPOSE_DENIED")
    parent = target.parent
    if not parent.is_dir():
        raise ConfigError("OUTPUT_ERROR")
    resolved_parent = parent.resolve()
    resolved_root = repo_root.resolve()
    if resolved_parent.is_relative_to(resolved_root):
        raise ConfigError("PURPOSE_DENIED")
    resolved_target = resolved_parent / target.name
    if resolved_target.is_relative_to(resolved_root):
        raise ConfigError("PURPOSE_DENIED")
    if target.exists() and target.is_dir():
        raise ConfigError("OUTPUT_ERROR")
    return resolved_target, resolved_parent


def _write_atomic_0600(target: Path, resolved_parent: Path, payload: str) -> None:
    if target.is_symlink():
        raise ConfigError("PURPOSE_DENIED")
    fd, tmp_str = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=resolved_parent,
    )
    tmp_path = Path(tmp_str)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if target.is_symlink():
            raise ConfigError("PURPOSE_DENIED")
        os.replace(tmp_path, target)
    except BaseException:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def _validate_aws_inputs(
    account_id: object, region: object, env: Mapping[str, str]
) -> tuple[str, str]:
    if region != collect.COURSE_REGION:
        raise ConfigError("CONFIG_INVALID")
    if not isinstance(account_id, str) or not ACCOUNT_ID_RE.fullmatch(account_id):
        raise ConfigError("CONFIG_INVALID")
    profile = env.get("AWS_PROFILE")
    if (
        not isinstance(profile, str)
        or not profile
        or profile != profile.strip()
        or not profile.isprintable()
        or any(c.isspace() for c in profile)
    ):
        raise ConfigError("CONFIG_INVALID")
    return account_id, profile


def _verify_sts_account(session: boto3.session.Session, cfg: Config, expected_account: str) -> None:
    with contextlib.closing(
        session.client(
            "sts",
            region_name=collect.COURSE_REGION,
            endpoint_url=None,
            config=cfg,
        )
    ) as sts:
        if sts.meta.region_name != collect.COURSE_REGION or not _valid_sts_endpoint(
            sts.meta.endpoint_url
        ):
            raise ConfigError("PURPOSE_DENIED")
        identity = sts.get_caller_identity()
    if not isinstance(identity, dict):
        raise ConfigError("ACCOUNT_MISMATCH")
    actual = identity.get("Account")
    if (
        not isinstance(actual, str)
        or not ACCOUNT_ID_RE.fullmatch(actual)
        or not hmac.compare_digest(actual, expected_account)
    ):
        raise ConfigError("ACCOUNT_MISMATCH")


def generate_course_report(
    *,
    manifest_path: str,
    account_id: str,
    region: str = collect.COURSE_REGION,
    output_path: str | None = None,
    comparison_records: str | None = None,
    env: Mapping[str, str] | None = None,
    clock: Clock | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Validate config, verify STS identity, read observe table read-only, and emit JSON."""
    environ = os.environ if env is None else env
    active_clock = Clock() if clock is None else clock
    root = _repo_root() if repo_root is None else repo_root

    expected_account, profile = _validate_aws_inputs(account_id, region, environ)
    output_target: tuple[Path, Path] | None = None
    if output_path is not None:
        output_target = _validate_output_target(output_path, root)
        if output_target[0].resolve() == Path(manifest_path).resolve():
            raise ConfigError("PURPOSE_DENIED")

    records = None
    if comparison_records is not None:
        from pjt03.common.clock import CANDIDATE_START

        path = Path(comparison_records).resolve(strict=True)
        if (
            output_target is None
            or path.is_relative_to(root)
            or path == output_target[0]
            or active_clock.now() < CANDIDATE_START
        ):
            raise ConfigError("PURPOSE_DENIED")
        records = json.loads(path.read_bytes())
        if not isinstance(records, dict):
            raise ConfigError("PURPOSE_DENIED")
    source, activated_at, probe_wait = _load_manifest(manifest_path)
    settings = Settings("course", "observe", None, False)
    cfg = _boto_config()
    session = boto3.session.Session(profile_name=profile, region_name=collect.COURSE_REGION)

    _verify_sts_account(session, cfg, expected_account)

    with contextlib.closing(
        session.client(
            "dynamodb",
            region_name=collect.COURSE_REGION,
            endpoint_url=None,
            config=cfg,
        )
    ) as ddb:
        if (
            ddb.meta.region_name != collect.COURSE_REGION
            or ddb.meta.endpoint_url != collect.COURSE_DYNAMODB_ENDPOINT
        ):
            raise ConfigError("PURPOSE_DENIED")
        store = Store(ddb, settings)
        report = build_observation_report(
            store,
            source,
            activated_at,
            utc(active_clock.now()),
            probe_wait=probe_wait,
        )

        if records is not None:
            from pjt03.evaluation.observed import comparison_bundle

            report = comparison_bundle(store, source, report, records, active_clock.now())
    payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if output_target is not None:
        _write_atomic_0600(output_target[0], output_target[1], payload)
    else:
        sys.stdout.write(payload)
        sys.stdout.flush()
    return report


def _build_parser() -> _BlindedArgumentParser:
    parser = _BlindedArgumentParser(prog="pjt03.entrypoints.report")
    parser.add_argument(
        "--comparison-records", help="Private development and seen lists after observation closes"
    )
    parser.add_argument("--manifest", required=True, help="Absolute path to A04 snapshot JSON")
    parser.add_argument("--account-id", required=True, help="Expected 12-digit AWS account ID")
    parser.add_argument(
        "--region",
        default=collect.COURSE_REGION,
        help="AWS region (must be us-east-1)",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional output JSON path outside the repository (mode 0600)",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    clock: Clock | None = None,
) -> int:
    try:
        args = _build_parser().parse_args(list(argv) if argv is not None else None)
        report = generate_course_report(
            manifest_path=args.manifest,
            account_id=args.account_id,
            region=args.region,
            output_path=args.output,
            comparison_records=args.comparison_records,
            env=env,
            clock=clock,
        )
        _log_summary("DONE", "OK", report.get("summary"))
        return 0
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
        return code
    except ConfigError as exc:
        raw_reason = exc.args[0] if exc.args else "CONFIG_INVALID"
        reason = raw_reason if raw_reason in SAFE_FAILURE_REASONS else "CONFIG_INVALID"
    except Conflict:
        reason = "STORE_CONFLICT"
    except (BotoCoreError, ClientError) as exc:
        _diagnose(exc)
        reason = "AWS_ERROR"
    except OSError as exc:
        _diagnose(exc)
        reason = "OUTPUT_ERROR"
    except Exception as exc:
        _diagnose(exc)
        reason = "UNEXPECTED"

    _log_summary("FAILED", reason)
    sys.stderr.write(json.dumps({"status": "FAILED", "reason": reason}, sort_keys=True) + "\n")
    sys.stderr.flush()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
