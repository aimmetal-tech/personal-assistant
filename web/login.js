const form = document.querySelector("#login");
const [submit, again] = form.querySelectorAll("button");
const statusLine = form.querySelector("output");
const email = form.elements.email;
const code = form.elements.code;
let token;
async function init() {
  const {siteKey} = await (await fetch("/api/auth/config")).json();
  const script = document.createElement("script");
  script.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
  script.onload = () => turnstile.render("#challenge", {
    sitekey: siteKey,
    callback(value) { token = value; submit.disabled = false; },
    "expired-callback"() { if (!code.required) turnstile.reset(); }
  });
  script.onerror = () => statusLine.textContent = "人机验证加载失败，请刷新重试";
  document.head.append(script);
}
again.onclick = () => location.reload();
form.onsubmit = async event => {
  event.preventDefault();
  submit.disabled = true;
  const verify = code.required;
  email.readOnly = true;
  try {
    const response = await fetch("/api/auth/" + (verify ? "verify" : "send-code"), {
      method: "POST", headers: {"X-Assistant": "web", "Content-Type": "application/json"},
      body: JSON.stringify({email: email.value, code: code.value, token})
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    if (verify) return location.replace("/");
    document.querySelector("#challenge").hidden = true;
    code.parentElement.hidden = again.hidden = false;
    code.required = true;
    submit.textContent = "登录";
    statusLine.textContent = "验证码已发送，5 分钟内有效";
    code.focus();
  } catch (error) {
    statusLine.textContent = error.message;
    if (!verify) { email.readOnly = false; turnstile.reset(); }
  } finally {
    submit.disabled = !code.required;
  }
};
init().catch(() => statusLine.textContent = "登录服务暂时不可用");
