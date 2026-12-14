"use strict";
for (const form of document.querySelectorAll("form")) {
  const result = form.querySelector(".feedback");
  const label = form.querySelector("output");
  const reset = () => { result.hidden = true; label.textContent = ""; };
  form.addEventListener("reset", reset);
  form.addEventListener("change", reset);
  form.addEventListener("submit", event => {
    event.preventDefault();
    const data = new FormData(form);
    const marks = ["choice", "reason"].map((key, i) =>
      data.get(key) === form.dataset.correct[i] ? "正解" : "もう一度"
    );
    result.hidden = false;
    label.textContent = "判断は" + marks[0] + "　／　理由は" + marks[1];
    result.focus({preventScroll:true});
    result.scrollIntoView({block:"nearest"});
  });
}
