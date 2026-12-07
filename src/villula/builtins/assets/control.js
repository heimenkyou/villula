"use strict";

// 仅增强原生表单的交互，提交仍由浏览器执行。
document.querySelectorAll(".password-toggle").forEach((button) => {
  button.addEventListener("click", () => {
    const input = button.parentElement.querySelector("input");
    const visible = input.type === "password";
    input.type = visible ? "text" : "password";
    button.setAttribute("aria-pressed", String(visible));
    button.setAttribute("aria-label", visible ? "隐藏密码" : "显示密码");
  });
});

document.querySelectorAll("form[data-submit-label]").forEach((form) => {
  form.addEventListener("submit", () => {
    const button = form.querySelector('button[type="submit"], button:not([type])');
    if (!button) return;
    const label = button.querySelector("[data-button-label]");
    if (label) label.textContent = form.dataset.submitLabel;
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
  });
});

const fileInput = document.querySelector('input[name="file"]');
const selectedFile = document.querySelector("#selected-file");
if (fileInput && selectedFile) {
  fileInput.addEventListener("change", () => {
    selectedFile.textContent = fileInput.files[0]?.name || "尚未选择文件";
  });
}

// 浏览器返回缓存页面时恢复按钮，避免原生表单停留在提交状态。
window.addEventListener("pageshow", () => {
  document.querySelectorAll('button[aria-busy="true"]').forEach((button) => {
    button.disabled = false;
    button.removeAttribute("aria-busy");
    const label = button.querySelector("[data-button-label]");
    if (label) label.textContent = button.dataset.originalLabel;
  });
});
document.querySelectorAll("button [data-button-label]").forEach((label) => {
  label.parentElement.dataset.originalLabel = label.textContent;
});
