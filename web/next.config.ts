import type { NextConfig } from "next";

if (process.env.NEXT_PUBLIC_PJT03_OPERATIONS === "1" && process.env.NEXT_PUBLIC_PJT03_OWNER === "1") {
  throw new Error("Choose either the operations or the private demo build.");
}

const config: NextConfig = {
  output: "export",
  trailingSlash: true,
  poweredByHeader: false,
  reactStrictMode: true,
  devIndicators: false,
};

export default config;
