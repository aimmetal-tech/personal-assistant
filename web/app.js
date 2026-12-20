const $ = selector => document.querySelector(selector);
const input = $("textarea");
const conversation = $("#conversation");
const messages = $("#messages");
const mobile = matchMedia("(max-width: 760px)");
let thread = crypto.randomUUID();
let busy = false;
let settings;

async function api(path, data) {
  const headers = { "X-Assistant": "web" };
  const options = { headers };
  if (data) {
    headers["Content-Type"] = "application/json";
    options.method = "POST";
    options.body = JSON.stringify(data);
  }
  const response = await fetch("/api/" + path, options);
  if (!response.headers.get("content-type")?.includes("application/json")) {
    throw new Error("本地服务异常，请检查终端。");
  }
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

function notice(error) {
  $("#notice").hidden = !error;
  $("#notice").textContent = error?.message || "";
}

function closeDrawer() {
  document.body.classList.remove("drawer");
}

$("#toggle").onclick = () => document.body.classList.toggle(mobile.matches ? "drawer" : "collapsed");
$("#shade").onclick = closeDrawer;
document.addEventListener("keydown", e => { if (e.key === "Escape") closeDrawer(); });

function showSettings(open) {
  closeDrawer();
  $("#preferences").hidden = !open;
  $("#back").hidden = !open;
  $("#settings").classList.toggle("active", open);
  conversation.hidden = open;
  $("#model").hidden = open;
  if (!open) resize();
}

$("#back").onclick = () => showSettings(false);
$("#settings").onclick = () => showSettings(true);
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
  messages.scrollTop = messages.scrollHeight;
  return row;
}

function highlight() {
  for (const btn of $("#threads").children) btn.classList.toggle("active", btn.dataset.id === thread);
}

async function listThreads() {
  const rows = await api("history");
  $("#threads").replaceChildren();
  for (const row of rows) {
    const btn = document.createElement("button");
    btn.dataset.id = row.id;
    btn.innerHTML = '<svg aria-hidden="true"><use href="#bubble"/></svg><span></span>';
    btn.lastChild.textContent = row.title;
    btn.onclick = () => openThread(row.id);
    $("#threads").append(btn);
  }
  highlight();
}

async function openThread(id) {
  if (busy) return;
  busy = true;
  notice();
  try {
    const rows = id ? await api("history?thread=" + encodeURIComponent(id)) : [];
    thread = id || crypto.randomUUID();
    input.value = "";
    messages.replaceChildren();
    conversation.classList.toggle("empty", !rows.length);
    showSettings(false);
    for (const entry of rows[0]?.messages || []) message(entry.role, entry.text);
    highlight();
    input.focus();
  } catch (error) {
    notice(error);
  } finally {
    busy = false;
    resize();
  }
}

$("#new").onclick = () => openThread();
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
  $("#new").disabled = true;
  $("#threads").inert = true;
  conversation.classList.remove("empty");
  input.value = "";
  resize();
  message("human", text);
  const waiting = message("waiting", "正在处理…");
  try {
    const { reply } = await api("chat", { text, thread });
    waiting.remove();
    message("ai", reply);
    await listThreads();
  } catch (error) {
    waiting.remove();
    notice(error);
  } finally {
    busy = false;
    $("#new").disabled = false;
    $("#threads").inert = false;
    resize();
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
  if (group === "EMBEDDING") {
    form.innerHTML = '<label>嵌入服务<select><option value="local">本机 Ollama</option><option value="remote">远程 · OpenAI 兼容</option></select></label>';
    provider = form.querySelector("select");
    provider.value = current.local ? "local" : "remote";
    $("#EMBEDDING small").textContent = current.local ? "本机 Ollama" : "远程";
  }
  const url = field("url", "服务地址", current.url, "url");
  url.placeholder = group === "LLM" ? "https://api.example.com" : "https://api.example.com/v1";
  const key = field("key", "API 密钥", "", "password");
  url.oninput = () => {
    key.required = !current.keySet || url.value.replace(/\/+$/, "") !== current.url.replace(/\/+$/, "");
    key.placeholder = key.required ? "输入密钥" : "已配置，留空保留";
  };
  url.oninput();
  if (group === "JUDGE") {
    current.model.forEach((name, i) => field("model", "裁判模型 " + (i + 1), name));
  } else {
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
  }
  const actions = document.createElement("div");
  actions.className = "actions";
  actions.innerHTML = '<output></output><button type="button">恢复默认</button><button type="submit">保存</button>';
  form.append(actions);
  const reset = actions.querySelector("button");
  reset.hidden = !current.saved;
  reset.onclick = () => {
    if (confirm("将删除此服务保存在本机的配置和密钥，恢复环境变量或默认值。继续吗？")) save({ reset: true });
  };
  form.onsubmit = e => {
    e.preventDefault();
    const names = new FormData(form).getAll("model");
    save({
      local: provider?.value === "local",
      url: url.value, key: key.value,
      model: group === "JUDGE" ? names : names[0]
    });
  };
  async function save(data) {
    form.inert = true;
    try {
      settings = await api("settings/" + group, data);
      renderForm(group);
      modelLabel();
      form.querySelector("output").textContent = data.reset ? "已恢复默认" : "已保存";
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
  settings = await api("settings");
  modelLabel();
  for (const group of Object.keys(settings)) renderForm(group);
  await listThreads();
}
start().catch(notice);
