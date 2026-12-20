const $ = selector => document.querySelector(selector);
const input = $("textarea");
const conversation = $("#conversation");
const messages = $("#messages");
let busy = true;
let settings;
let account;
let before;
let loading = false;
let generation = 0;
let poll;
let retry;
let turns = [];

async function api(path, data) {
  const headers = { "X-Assistant": "web" };
  if (account) headers["X-Account"] = account.uid;
  const options = { headers };
  if (data) {
    headers["Content-Type"] = "application/json";
    options.method = "POST";
    options.body = JSON.stringify(data);
  }
  const response = await fetch("/api/" + path, options);
  if (response.status === 401) { location.reload(); throw new Error("请重新登录"); }
  if (!response.headers.get("content-type")?.includes("application/json")) {
    throw new Error("服务暂时不可用，请稍后重试。");
  }
  const result = await response.json();
  if (!response.ok) throw Object.assign(new Error(result.error), { pending: result.pending });
  return result;
}

function notice(error) {
  $("#notice").hidden = !error;
  $("#notice").textContent = error?.message || "";
}

function showSettings(open) {
  $("#preferences").hidden = !open;
  $("#back").hidden = !open;
  conversation.hidden = open;
  $("#model").hidden = open;
  if (!open) {
    messages.replaceChildren();
    turns = [];
    before = null;
    sync().catch(notice);
    resize();
    input.focus();
  }
}

$("#back").onclick = () => showSettings(false);
$("#model").onclick = () => {
  showSettings(true);
  $("#LLM").open = true;
  $("#preferences").scrollTop = 0;
};

function resize() {
  input.style.height = "auto";
  input.style.height = input.scrollHeight + "px";
  $("#send").disabled = busy || !input.value.trim();
}

function message(role, text) {
  const row = document.createElement("article");
  row.className = role;
  if (role !== "human") row.innerHTML = '<svg aria-hidden="true"><use href="#plane"/></svg>';
  const body = document.createElement("p");
  body.textContent = text;
  row.append(body);
  messages.append(row);
  return row;
}

function renderTurns(older) {
  const offset = messages.scrollHeight - messages.scrollTop;
  messages.replaceChildren();
  conversation.classList.toggle("empty", !turns.length);
  let day;
  for (const t of turns) {
    if (t.day !== day) {
      day = t.day;
      const divider = document.createElement("div");
      divider.className = "day";
      divider.textContent = day;
      messages.append(divider);
    }
    message("human", t.request);
    if (t.reply) message("ai", t.reply);
    if (t.status === "running") message("waiting", "正在处理…");
  }
  messages.scrollTop = messages.scrollHeight - (older ? offset : 0);
}

async function sync(older = false) {
  if (older && (loading || busy || !before)) return;
  const id = ++generation;
  loading = true;
  clearTimeout(poll);
  try {
    const page = await api(older ? "history?before=" + before : "history");
    if (generation !== id) return;
    before = page.next_before;
    turns = older ? [...page.turns, ...turns] : page.turns;
    renderTurns(older);
    if (turns.some(t => t.status === "running")) {
      poll = setTimeout(() => { if (!busy) sync().catch(notice); }, 1500);
    }
  } finally {
    if (id === generation) loading = false;
  }
}

messages.onscroll = () => {
  if (messages.scrollTop < 50 && !conversation.hidden) sync(true).catch(notice);
};
window.addEventListener("focus", () => {
  if (!busy && !conversation.hidden) sync().catch(notice);
});
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && conversation.hidden) showSettings(false);
});

for (const button of $("#suggestions").children) {
  button.onclick = () => {
    input.value = button.dataset.text;
    resize();
    input.focus();
  };
}
input.oninput = resize;
input.onkeydown = e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    if (!$("#send").disabled) $("#composer").requestSubmit();
  }
};

$("#composer").onsubmit = async e => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text || busy) return;
  if (!settings?.LLM.keySet || !settings.LLM.model || !settings.LLM.url) {
    $("#model").click();
    return;
  }
  notice();
  busy = true;
  generation++;
  clearTimeout(poll);
  conversation.classList.remove("empty");
  input.value = "";
  resize();
  const data = retry?.text === text ? retry : { text, request_id: crypto.randomUUID() };
  message("human", text);
  const waiting = message("waiting", "正在处理…");
  messages.scrollTop = messages.scrollHeight;
  try {
    const result = await api("chat", data);
    if (result.forgotten) {
      messages.replaceChildren();
      turns = [];
      $("#confirmed").hidden = false;
      setTimeout(() => { $("#confirmed").hidden = true; }, 3000);
    }
    retry = null;
  } catch (error) {
    if (error instanceof TypeError || error.pending) {
      retry = data;
      if (!input.value) input.value = text;
    } else {
      retry = null;
    }
    notice(error);
  } finally {
    waiting.remove();
    await sync().catch(notice);
    busy = false;
    resize();
    if (!conversation.hidden) input.focus();
  }
};

function modelLabel() {
  $("#model span").textContent = settings.LLM.model || "配置大模型";
}

function renderForm(group) {
  const current = settings[group];
  const form = $("#" + group + " form");
  form.replaceChildren();
  function field(name, title, value, type = "text") {
    const label = document.createElement("label");
    label.textContent = title;
    const control = document.createElement("input");
    control.type = type;
    control.name = name;
    control.value = value;
    control.required = true;
    control.autocomplete = type === "password" ? "new-password" : "off";
    control.spellcheck = false;
    label.append(control);
    form.append(label);
    return control;
  }
  let provider;
  if (!account && group === "EMBEDDING") {
    form.innerHTML = '<label>嵌入服务<select><option value="local">本机 Ollama</option><option value="remote">远程 · OpenAI 兼容</option></select></label>';
    provider = form.querySelector("select");
    provider.value = current.local ? "local" : "remote";
    $("#EMBEDDING small").textContent = current.local ? "本机 Ollama" : "远程";
  }
  let url = field("url", "服务地址", current.url, "url");
  if (account) {
    const select = document.createElement("select");
    for (const address of current.urls) {
      select.add(new Option(address.includes("deepseek.com") ? "DeepSeek" : "百炼", address));
    }
    if (current.url) select.value = current.url;
    url.replaceWith(select);
    url = select;
    if (group === "EMBEDDING") $("#EMBEDDING small").textContent = "百炼";
  }
  url.placeholder = group === "LLM" ? "https://api.example.com" : "https://api.example.com/v1";
  if (group === "INTENT") url.placeholder = "https://dashscope.aliyuncs.com/compatible-mode/v1";
  const key = field("key", "API 密钥", "", "password");
  url.oninput = () => {
    key.required = !current.keySet || url.value.replace(/\/+$/, "") !== current.url.replace(/\/+$/, "");
    key.placeholder = key.required ? "输入密钥" : "已配置，留空保留";
  };
  url.oninput();
  const model = field("model", "模型名称", current.model);
  if (provider) {
    const models = { local: "qwen3-embedding:0.6b", remote: "" };
    let previous = provider.value;
    provider.onchange = () => {
      const local = provider.value === "local";
      for (const control of [url, key]) {
        control.disabled = local;
        control.parentElement.hidden = local;
      }
      models[previous] = model.value;
      previous = provider.value;
      model.value = models[previous];
    };
    provider.onchange();
  }
  const actions = document.createElement("div");
  actions.className = "actions";
  actions.innerHTML = '<output></output><button type="button">恢复默认</button><button type="submit">保存</button>';
  form.append(actions);
  const reset = actions.querySelector("button");
  if (account) reset.textContent = "清除配置";
  reset.hidden = !current.saved;
  reset.onclick = () => {
    if (confirm(account ? "将删除此服务的配置和密钥。继续吗？" : "将删除此服务保存在本机的配置和密钥，恢复环境变量或默认值。继续吗？")) save({ reset: true });
  };
  form.onsubmit = e => {
    e.preventDefault();
    save({
      local: provider?.value === "local",
      url: url.value, key: key.value,
      model: model.value
    });
  };
  async function save(data) {
    form.inert = true;
    try {
      settings = await api("settings/" + group, data);
      renderForm(group);
      modelLabel();
      form.querySelector("output").textContent = data.reset ? (account ? "已清除" : "已恢复默认") : "已保存";
    } catch (error) {
      const output = form.querySelector("output");
      output.className = "error";
      output.textContent = error.message;
    } finally {
      form.inert = false;
    }
  }
}

async function start() {
  const me = await fetch("/api/auth/me");
  if (me.ok) {
    account = await me.json();
    $("#account").hidden = false;
    $("#account span").textContent = account.email;
    $("#logout").onclick = async () => {
      await api("auth/logout", {});
      location.replace("/login");
    };
    const worker = $("#worker");
    worker.checked = account.enabled;
    worker.onchange = async () => {
      worker.disabled = true;
      try { await api("settings/worker", {enabled: worker.checked}); }
      catch (error) { worker.checked = !worker.checked; notice(error); }
      finally { worker.disabled = false; }
    };
  } else if (me.status !== 404) {
    location.replace("/login");
    return;
  }
  settings = await api("settings");
  modelLabel();
  for (const group of Object.keys(settings)) renderForm(group);
  await sync();
  busy = false;
  resize();
  input.focus();
}
start().catch(notice);
