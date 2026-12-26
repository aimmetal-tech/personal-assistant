import { test, expect, type Page } from "@playwright/test";

test.use({ launchOptions: { ignoreDefaultArgs: ["--hide-scrollbars"] } });

const password = "local e2e passphrase";

async function register(
  page: Page,
  email = "test-" + Date.now() + "@example.com",
  mode: "site" | "fallback" | "separate" | "private" = "private",
) {
  await page.route("https://challenges.cloudflare.com/**", (route) =>
    route.fulfill({
      contentType: "application/javascript",
      body: "window.turnstile={render:(_,opts)=>{opts.callback('test');return 'widget'},reset:()=>{},remove:()=>{}}",
    }),
  );
  await page.goto("/login");
  await page.getByRole("button", { name: "注册或设置密码" }).click();
  await page.getByPlaceholder("name@example.com").fill(email);
  await page.getByRole("button", { name: "发送验证码" }).click();
  const otp = await page.getByRole("status").innerText();
  await page.getByLabel("邮箱验证码").fill(otp.match(/[0-9]{6}/)![0]);
  await page.getByLabel("新密码").fill(password);
  const submit = page.getByRole("button", { name: "设置密码并登录" });
  const confirmation = page.getByLabel("确认密码");
  await expect(submit).toBeDisabled();
  await confirmation.fill("different e2e passphrase");
  await expect(page.getByText("两次输入的密码不一致")).toBeVisible();
  await expect(submit).toBeDisabled();
  await confirmation.fill(password);
  await expect(page.getByText("两次输入的密码不一致")).toHaveCount(0);
  await submit.click();
  await expect(page).toHaveURL("/");
  await guide(page, false, mode);
}
async function guide(page: Page, reuseModel = false, mode = "private") {
  const click = (name: string) =>
    page.getByRole("button", { name, exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "我该怎么称呼你？" }),
  ).toBeVisible();
  await expect(page.getByLabel("助理名字")).toHaveCount(0);
  await expect
    .poll(() =>
      page
        .getByRole("img", { name: "夸夸" })
        .evaluate((el) => (el as HTMLImageElement).naturalWidth),
    )
    .toBeGreaterThan(0);
  const avatar = page.getByRole("img", { name: "夸夸" });
  await expect
    .poll(() => avatar.evaluate((el) => (el as HTMLImageElement).currentSrc))
    .toContain("kuakua-idle");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await expect
    .poll(() => avatar.evaluate((el) => (el as HTMLImageElement).currentSrc))
    .not.toContain("kuakua-idle");
  await expect
    .poll(() => avatar.evaluate((el) => (el as HTMLImageElement).naturalWidth))
    .toBe(288);
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.screenshot({
    path: test.info().outputPath("guide.png"),
    animations: "disabled",
  });
  if (page.viewportSize()!.width < 400)
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(375);
  await page.getByLabel("你的称呼").fill("小明");
  await click("继续");
  await expect(page.getByLabel("个人背景")).toBeVisible();
  await page.reload();
  await click("跳过");
  await click("跳过");
  await click("简洁直接");
  await click("继续");
  if (mode === "site" || mode === "fallback") {
    await expect(page.getByText("site-vision")).toBeVisible();
    await expect(page.getByLabel("千问按量 Embedding Key")).toHaveCount(0);
    await page.getByLabel(/我已知晓并同意/).check();
    await click("验证并继续");
    if (mode === "fallback") {
      await expect(page.getByRole("alert")).toHaveText("统一密钥无效");
      await click("使用个人密钥");
      await expect(
        page.getByRole("button", { name: "验证并继续" }),
      ).toBeDisabled();
      await page
        .getByLabel("千问按量 Embedding Key")
        .fill("synthetic-fallback");
      await click("验证并继续");
    }
  } else {
    if (reuseModel) {
      await expect(
        page.getByText("preview-chat", { exact: true }),
      ).toBeVisible();
    } else {
      if (mode === "separate") {
        await page.getByRole("button", { name: /site-vision/ }).click();
      } else {
        await expect(
          page.getByRole("button", { name: "测试连接" }),
        ).toBeDisabled();
        await click("配置对话模型");
      }
      await click("百炼");
      await page.getByLabel("API Key").fill("preview-only");
      await page.getByLabel("API 地址").fill("https://198.18.1.150");
      await expect(page.getByLabel("API Key")).toHaveValue("preview-only");
      await click("保存");
      await page.getByRole("combobox", { name: "选择模型" }).click();
      await page.getByPlaceholder("搜索或输入模型 ID…").fill("preview-chat");
      await page.getByRole("option", { name: /preview-chat/ }).click();
      await click("保存");
    }
    await expect(page.getByRole("status")).toHaveText("连接成功");
    await click("继续");
    if (!reuseModel) {
      await expect(
        page.getByRole("button", { name: "验证并保存" }),
      ).toBeDisabled();
      if (mode === "separate") {
        await page.getByLabel(/我已知晓并同意/).check();
        await click("验证并保存");
        await expect(page.getByRole("alert")).toHaveText("统一密钥无效");
        await click("使用个人密钥");
        await expect(
          page.getByRole("button", { name: "验证并保存" }),
        ).toBeDisabled();
      }
      await page.getByLabel("千问按量 Embedding Key").fill("preview-embed-key");
      await page.getByLabel(/我已知晓并同意/).check();
      await click("验证并保存");
    }
    await expect(page.getByRole("status")).toContainText("验证通过");
    await click("继续");
  }
  await expect(page.getByText("很高兴认识你，小明")).toBeVisible();
  await page.route(
    "**/api/onboarding/greeting",
    async (route) => {
      await expect(
        page.getByRole("status", { name: "正在输入" }),
      ).toBeVisible();
      await route.continue();
    },
    { times: 1 },
  );
  await click("开始聊天");
  await expect(page.getByRole("group", { name: "给助理取名" })).toBeVisible();
  await page.screenshot({
    path: test.info().outputPath("naming.png"),
    animations: "disabled",
  });
  await page.reload();
  await expect(
    page.getByRole("log").getByText(/你想给我起个什么名字/),
  ).toHaveCount(1);
  await expect(page.getByPlaceholder("给夸夸发消息…")).toBeVisible();
  await expect(page.getByRole("log").locator("img")).toHaveCount(0);
  await expect(page.getByRole("img", { name: "夸夸" })).toHaveCount(1);
  const centered = await page.locator("main header img").evaluate((el) => {
    const img = el.getBoundingClientRect();
    const bar = el.closest("header")!.getBoundingClientRect();
    return Math.abs(img.left + img.width / 2 - bar.left - bar.width / 2);
  });
  expect(centered).toBeLessThan(1);
  await page.screenshot({
    path: test.info().outputPath("avatar.png"),
    animations: "disabled",
  });
}

test("register, edit independent drafts, bind a model and revoke session", async ({
  page,
}) => {
  const email = "settings-" + Date.now() + "@example.com";
  await register(page, email);
  await page.route(
    "**/api/chat",
    async (route) => {
      await expect(
        page.getByRole("log").getByRole("status", { name: "正在输入" }),
      ).toBeVisible();
      await route.continue();
    },
    { times: 1 },
  );
  await page
    .getByRole("group", { name: "给助理取名" })
    .getByRole("button", { name: "夸夸" })
    .click();
  await expect(page.getByText("我喜欢夸夸这个名字！")).toBeVisible();
  await page.getByRole("button", { name: "设置", exact: true }).click();
  const panel = page.getByRole("main", { name: "设置" });
  await expect(panel.getByText("有未保存的更改")).toHaveCount(0);
  await panel.getByRole("button", { name: "DeepSeek" }).click();
  await panel.getByLabel("API Key").fill("other-service");
  await panel.getByText("‹ 服务商列表").click();
  await panel.getByRole("button", { name: "OpenAI", exact: true }).click();
  await panel.getByLabel("API Key").fill("another-draft");
  await panel.getByText("‹ 服务商列表").click();
  await panel.getByRole("button", { name: "DeepSeek" }).click();
  await expect(panel.getByLabel("API Key")).toHaveValue("other-service");
  await page.goBack();
  await expect(page).toHaveURL("/");
  await page.goForward();
  await expect(panel.getByLabel("API Key")).toHaveValue("other-service");
  await panel.getByText("‹ 服务商列表").click();
  await panel.getByRole("button", { name: "OpenAI", exact: true }).click();
  await expect(panel.getByLabel("API Key")).toHaveValue("another-draft");
  await panel.getByText("放弃更改").click();
  await panel.getByRole("button", { name: "DeepSeek" }).click();
  await panel
    .getByLabel("API 地址")
    .fill("https://198.18.1.149/compatible-mode");
  await expect(panel.getByLabel("API Key")).toHaveValue("other-service");
  await panel.getByLabel("API Key").fill("test-only");
  await panel.getByLabel("接口协议").selectOption("openai-completions");
  await expect(
    panel.getByText("https://198.18.1.149/compatible-mode/v1/chat/completions"),
  ).toBeVisible();
  await panel
    .getByLabel("API 地址")
    .fill("https://198.18.1.149/compatible-mode/");
  await expect(panel.getByLabel("API Key")).toHaveValue("test-only");
  await page.route("**/api/providers/detect", (r) =>
    r.fulfill({ json: { models: ["abc", "test-model"] } }),
  );
  await panel.getByRole("button", { name: "检测模型列表" }).click();
  await expect(panel.getByRole("status")).toContainText("2 个模型");
  await panel.getByRole("button", { name: "记忆管理" }).click();
  await panel.getByRole("switch").click();
  await panel.getByRole("button", { name: "保存", exact: true }).click();
  await expect(panel.getByText("有未保存的更改")).toBeVisible();
  await panel.getByRole("button", { name: "服务商管理" }).click();
  await expect(panel.getByLabel("API Key")).toHaveValue("test-only");
  await panel.getByRole("button", { name: "保存", exact: true }).click();
  await expect(panel.getByText("有未保存的更改")).toHaveCount(0);
  await panel.getByRole("button", { name: /DeepSeek.*198/ }).click();
  await panel.getByLabel("接口协议").selectOption("openai-responses");
  await expect(panel.getByText("2 个模型", { exact: true })).toHaveCount(0);
  await panel.getByRole("button", { name: "检测模型列表" }).click();
  await expect(panel.getByRole("status")).toContainText("2 个模型");
  await expect(
    panel.getByText("https://198.18.1.149/compatible-mode/v1/responses"),
  ).toBeVisible();
  await expect(panel.getByLabel("API Key")).toHaveValue("");
  await expect(panel.getByPlaceholder("已配置，留空保留")).toBeVisible();
  await panel.getByRole("button", { name: "保存", exact: true }).click();
  await expect(panel.getByText("添加服务商")).toBeVisible();
  await panel.getByRole("button", { name: "大模型" }).click();
  await panel.locator("select").selectOption({ label: "DeepSeek" });
  await panel.getByRole("combobox", { name: "选择模型" }).click();
  await page.getByPlaceholder("搜索或输入模型 ID…").fill("test-model");
  await page.getByRole("option", { name: "test-model" }).click();
  const chooseModel = async (id: string) => {
    await panel.getByRole("combobox", { name: "选择模型" }).click();
    await page.getByPlaceholder("搜索或输入模型 ID…").fill(id);
    await page.getByRole("option", { name: new RegExp(id) }).click();
  };
  await panel.locator("select").selectOption({ label: "百炼" });
  await chooseModel("unsaved-a");
  await panel.getByText("放弃更改").click();
  await expect(panel.getByRole("combobox", { name: "选择模型" })).toContainText(
    "preview-chat",
  );
  await chooseModel("preserved-a");
  await panel.locator("select").selectOption({ label: "DeepSeek" });
  await expect(panel.getByRole("combobox", { name: "选择模型" })).toContainText(
    "test-model",
  );
  await panel.getByRole("button", { name: "保存", exact: true }).click();
  await expect(panel.getByText("自定义", { exact: true })).toBeVisible();
  await panel.locator("select").selectOption({ label: "百炼" });
  await expect(panel.getByRole("combobox", { name: "选择模型" })).toContainText(
    "preserved-a",
  );
  await panel.getByText("放弃更改").click();
  await expect(panel.getByRole("combobox", { name: "选择模型" })).toContainText(
    "test-model",
  );
  await panel.getByRole("button", { name: "检测模型列表" }).click();
  await expect(panel.getByRole("status")).toContainText("2 个模型");
  await expect(panel.getByText("有未保存的更改")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await page.reload();
  await expect(page.getByText("test-model")).toBeVisible();
  await expect(
    page.getByRole("log").getByText("我喜欢夸夸这个名字！"),
  ).toBeVisible();
  await page.getByPlaceholder("给夸夸发消息…").fill("你好");
  await page.getByRole("button", { name: "发送", exact: true }).click();
  await expect(page.getByRole("log")).toContainText("收到：你好");
  await page.getByRole("button", { name: "设置", exact: true }).click();
  await panel.getByRole("button", { name: "账号" }).click();
  await panel.getByRole("button", { name: "退出登录" }).click();
  await expect(page).toHaveURL("/login");
  const verificationRequests: string[] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (
      url.hostname === "challenges.cloudflare.com" ||
      ["/api/auth/config", "/api/auth/send-code"].includes(url.pathname)
    ) {
      verificationRequests.push(request.url());
    }
  });
  await page.reload();
  await page.getByLabel("邮箱地址").fill(email);
  await expect(page.getByLabel("确认密码")).toHaveCount(0);
  await page.getByLabel("密码", { exact: true }).fill("wrong e2e passphrase");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await expect(page.getByRole("alert")).toHaveText("邮箱或密码错误");
  await page.getByLabel("密码", { exact: true }).fill(password);
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await expect(page).toHaveURL("/");
  await expect(page.getByText("test-model")).toBeVisible();
  expect(verificationRequests).toEqual([]);
  await page.getByRole("button", { name: "设置", exact: true }).click();
  await panel.getByRole("button", { name: "个人资料" }).click();
  await expect(panel.getByLabel("你的称呼")).toHaveValue("小明");
  await panel.getByLabel("助理名字").fill("星星");
  await panel.getByRole("button", { name: "保存", exact: true }).click();
  await expect(panel.getByRole("status")).toHaveText("已保存");
  await page.keyboard.press("Escape");
  await expect(page.getByPlaceholder("给星星发消息…")).toBeVisible();
});

test("navigate a thousand real turns without mounting the full timeline", async ({
  page,
}) => {
  await register(page, "history@example.com");
  const log = page.getByRole("log");
  await expect(log.locator('[data-seq="1000"]')).toBeInViewport();
  expect(await log.locator("article").count()).toBeLessThan(35);
  await expect(page.getByLabel("对话详情")).toHaveCount(0);
  await log.evaluate((el) => {
    el.scrollTop = 70;
  });
  // The new greeting follows the 1,000 seeded exchanges.
  const older = log.locator('[data-seq="951"]');
  await expect(older).toBeAttached();
  const composer = page.locator(".chat-composer");
  const header = page.locator("main header");
  for (const layer of [header, composer]) {
    const overlay = await layer.evaluate((el) => {
      const style = getComputedStyle(el, "::before");
      const box = el.getBoundingClientRect();
      const list = el
        .closest("main")!
        .querySelector('[role="log"]')!
        .getBoundingClientRect();
      return {
        blur: style.backdropFilter,
        mask: style.maskImage,
        overlap:
          Math.min(box.bottom, list.bottom) - Math.max(box.top, list.top),
      };
    });
    expect(overlay.blur).toContain("blur(");
    expect(overlay.mask).toContain("linear-gradient");
    expect(overlay.overlap).toBeGreaterThan(80);
  }
  expect(
    await log.evaluate((el) => {
      const rect = el.getBoundingClientRect();
      return (
        document.elementFromPoint(
          rect.left + rect.width / 2 - 180,
          rect.top + 32,
        ) === el
      );
    }),
  ).toBe(true);
  await page.screenshot({
    path: test.info().outputPath("timeline-edges.png"),
    animations: "disabled",
  });
  await expect(log.locator('[data-seq="952"]')).toBeInViewport();
  await log.evaluate((el) => {
    el.scrollBy(0, -180);
  });
  await expect(older).toBeInViewport();
  expect(await log.locator("article").count()).toBeLessThan(35);
  await older.getByLabel("引用我的消息", { exact: true }).click();
  const context = await askAboutPage(page, "复述引用");
  expect(context.quoted_message).toEqual({ seq: 951, role: "user" });
  expect(context.at_latest).toBe(false);
  expect(
    context.visible_messages.every((m: { seq: number }) => m.seq < 1000),
  ).toBeTruthy();
  await page.reload();
  await page.getByLabel("跳转到引用消息").click();
  await expect(older).toBeInViewport();
  await test.step("messages and composer share both edges with a native scrollbar", async () => {
    for (const width of [1700, 1040, 780, 375]) {
      await page.setViewportSize({ width, height: 640 });
      if (width === 780) await page.getByLabel("收起侧栏").click();
      await expect(page.locator("main")).toHaveCSS(
        "width",
        (width >= 1040 ? width - 264 : width) + "px",
      );
      const edges = await log.evaluate((el) => {
        const form = el
          .closest("main")!
          .querySelector("form")!
          .getBoundingClientRect();
        const left = el
          .querySelector(".reply-markdown")!
          .getBoundingClientRect().left;
        const right = el
          .querySelector('[data-message-role="user"]')!
          .getBoundingClientRect().right;
        return {
          scrolls: el.scrollHeight > el.clientHeight,
          gutter: el.getBoundingClientRect().width - el.clientWidth,
          left: left - form.left,
          right: right - form.right,
          overflow: el.scrollWidth - el.clientWidth,
        };
      });
      expect(edges.scrolls).toBe(true);
      expect(edges.gutter).toBeGreaterThan(0);
      expect.soft(edges.left, JSON.stringify({ width, ...edges })).toBe(0);
      expect.soft(edges.right, JSON.stringify({ width, ...edges })).toBe(0);
      expect.soft(edges.overflow).toBe(0);
    }
  });
});

test("mobile navigation, themes and in-memory drafts", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 760 });
  await register(page);
  await page.getByRole("button", { name: "自己取名" }).click();
  await page.getByLabel("助理名字").fill("小橘");
  await page.getByRole("button", { name: "确认名字" }).click();
  await expect(page.getByPlaceholder("给小橘发消息…")).toBeVisible();
  await expect(
    page.getByRole("button", { name: "查看小橘的简介" }),
  ).toContainText("小橘");
  await page.route(
    "**/api/profile",
    async (route) => {
      const response = await route.fetch();
      const json = await response.json();
      json.fields.assistantName = "夸夸";
      await route.fulfill({ response, json });
    },
    { times: 1 },
  );
  await page.route(
    "**/api/history",
    async (route) => {
      const response = await route.fetch();
      const json = await response.json();
      json.turns.pop();
      json.pending = true;
      await route.fulfill({ response, json });
    },
    { times: 1 },
  );
  // Drop the first stream before the snapshot. Reconnection must reconcile the stale history.
  await page.route(
    "**/api/events",
    (route) =>
      route.fulfill({
        contentType: "text/event-stream",
        body: ": heartbeat\n\n",
      }),
    { times: 1 },
  );
  await page.reload();
  await expect(page.getByRole("status", { name: "正在输入" })).toBeVisible();
  await expect(page.getByText("重新连接中")).toBeVisible();
  await expect(page.getByPlaceholder("给小橘发消息…")).toBeVisible();
  await expect(page.getByRole("group", { name: "给助理取名" })).toHaveCount(0);
  await expect(page.getByRole("log")).toHaveCSS("color", "rgb(56, 64, 82)");
  await page.getByLabel("切换主题").click();
  await expect(page.getByRole("log")).toHaveCSS("color", "rgb(209, 213, 223)");
  await expect(page.locator("html")).toHaveClass(/dark/);
  await page.getByLabel("打开侧栏").click();
  await page.getByRole("button", { name: "设置", exact: true }).click();
  const dialog = page.getByRole("main", { name: "设置" });
  await dialog.getByRole("button", { name: "自定义" }).click();
  await dialog.getByLabel("服务商名称").fill("测试");
  await expect(dialog.getByText("有未保存的更改")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page).toHaveURL("/");
  await page.goBack();
  await expect(page).toHaveURL("/settings");
  await expect(dialog.getByLabel("服务商名称")).toHaveValue("测试");
  await dialog.getByText("放弃更改").click();
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
  await page.reload();
  await expect(page.locator("html")).toHaveClass(/dark/);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(375);
});

test("independent side conversations and retry", async ({ page }) => {
  await register(page);
  const click = (name: string) =>
    page.getByRole("button", { name, exact: true }).click();
  const input = page.getByRole("textbox", { name: "消息" });
  await input.fill("主对话草稿");
  await click("新建旁聊");
  await expect(input).toHaveValue("");
  await input.fill("旁聊原文");
  await click("发送");
  await click("主对话");
  await expect(input).toHaveValue("主对话草稿");
  await expect(page.getByRole("log")).not.toContainText("旁聊原文");
  await click("模拟主题");
  await expect(page.getByRole("log")).toContainText("收到：旁聊原文");
  const ids: string[] = [];
  await page.route(
    "**/api/chat",
    (route) => {
      ids.push(route.request().postDataJSON().request_id);
      return route.abort();
    },
    { times: 2 },
  );
  await input.fill("待办");
  await click("发送");
  await expect(input).toHaveValue("待办");
  await click("主对话");
  await click("模拟主题");
  await expect(input).toHaveValue("待办");
  await click("发送");
  await expect.poll(() => ids.length).toBe(2);
  expect(ids[0]).toBe(ids[1]);
  // Wait for the failed retry to restore the draft and focus before opening the menu.
  await expect(input).toHaveValue("待办");
  await expect(input).toBeFocused();
  await click("管理模拟主题");
  await click("重命名");
  await page.getByLabel("旁聊标题").fill("旅行");
  await click("保存");
  await click("主对话");
  await page.reload();
  await expect(page.getByRole("log")).toContainText("起个什么名字");
  await click("旅行");
  await expect(page.getByRole("log")).toContainText("收到：旁聊原文");
  await click("管理旅行");
  await click("删除旁聊");
  await click("确认删除");
  await expect(page.getByRole("button", { name: "旅行" })).toHaveCount(0);
});

test("chat icon grid and header alignment at four viewport sizes", async ({
  page,
}) => {
  test.setTimeout(90000);
  await register(page);
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
  await button("新建旁聊").click();
  await button("管理新旁聊").click();
  await button("重命名").click();
  const title = "讨论设计方案和接下来的项目规划";
  await page.getByLabel("旁聊标题").fill(title);
  await button("保存").click();
  await expect(button(title)).toBeVisible();
  const center = async (selector: string) => {
    const box = await page.locator(selector).first().boundingBox();
    expect(box).not.toBeNull();
    return { x: box!.x + box!.width / 2, y: box!.y + box!.height / 2 };
  };
  const near = (actual: number, expected: number) =>
    expect(Math.abs(actual - expected)).toBeLessThanOrEqual(1);
  for (const width of [1280, 1920, 768, 375]) {
    await page.setViewportSize({ width, height: 800 });
    const opened = 'aside [aria-label="收起侧栏"] svg';
    const closed = 'header [aria-label="打开侧栏"] svg';
    const theme = 'header [aria-label="切换主题"] svg:visible';
    const header = page.locator("main header");
    await expect(header).toHaveCSS(
      "width",
      (width < 768 ? width : width - 264) + "px",
    );
    near((await center(opened)).y, 32);
    near((await center(theme)).y, 32);
    near((await center("main header span[title]")).y, 32);
    for (const selector of [
      "aside nav button[aria-current] svg",
      "aside nav button:not([aria-label]) svg",
      "aside .lucide-settings",
      "aside .lucide-user-round",
    ]) {
      near((await center(selector)).x, 34);
    }
    for (const selector of [
      opened,
      "aside [aria-label='新建旁聊'] svg",
      "aside [aria-label^='管理'] svg",
    ]) {
      near((await center(selector)).x, 230);
    }
    await page.screenshot({
      path: test.info().outputPath("expanded-" + width + ".png"),
      animations: "disabled",
    });
    await button("收起侧栏").click();
    await expect(header).toHaveCSS("width", width + "px");
    await expect(page.locator("aside").locator("..")).toHaveCSS("width", "0px");
    near((await center(closed)).y, 32);
    near((await center(closed)).x, 34);
    near((await center(theme)).y, 32);
    near((await center(theme)).x, width - 34);
    await button("切换主题").click();
    near((await center(theme)).y, 32);
    near((await center(theme)).x, width - 34);
    near((await center("main header img")).x, width / 2);
    const attachment = await center("form [aria-label='添加附件'] svg");
    near(attachment.y, (await center("form [aria-label='发送'] svg")).y);
    near(attachment.y, (await center("form .lucide-chevron-down")).y);
    expect(
      await page
        .locator("main header span[title]")
        .first()
        .evaluate(
          (el) =>
            el.getBoundingClientRect().right <=
            el.closest("header")!.querySelector("img")!.getBoundingClientRect()
              .left,
        ),
    ).toBeTruthy();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
    await page.screenshot({
      path: test.info().outputPath("collapsed-" + width + ".png"),
      animations: "disabled",
    });
    await button("打开侧栏").click();
    await expect(page.locator("aside").locator("..")).toHaveCSS(
      "width",
      "264px",
    );
  }
});

test("assistant bubbles fit short replies and cap long Markdown without clipping", async ({
  page,
}) => {
  await register(page);
  const text = [
    "我会先讲清楚一个关键选择，再用结果说明它为什么值得做。这样面试官看简历时能迅速找到重点，追问时你也有细节可以展开。",
    "",
    "**简历上留三件事**",
    "",
    "- **场景**，团队遇到了什么具体问题？",
    "- **行动**，你做了哪个关键决定？当时还有哪些可选方案？",
    "- **结果**，用能核实的数据说明变化。没有数据时，可以写清楚验收方式。",
    "",
    "举个例子，介绍最近做的消息引用功能时，可以先说用户翻到旧消息后遇到的困难，再解释如何定位原文，最后讲一讲你如何验证它在长对话里仍然可用。",
  ].join("\n");
  await page.route("**/api/history*", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    json.turns = [
      {
        seq: 1,
        kind: "chat",
        day: "2026-12-24",
        request: "可以帮我看看简历吗？",
        reply: "当然可以。",
        status: "done",
      },
      {
        seq: 2,
        kind: "chat",
        day: "2026-12-24",
        request: "项目经历怎么写才清楚？",
        reply: text,
        status: "done",
      },
    ];
    await route.fulfill({ response, json });
  });
  await page.setViewportSize({ width: 1920, height: 1000 });
  await page.reload();
  const log = page.getByRole("log"),
    replies = log.locator(".reply-markdown");
  await expect(replies).toHaveCount(2);
  const short = replies.first(),
    long = replies.last();
  const width = async (el: typeof short) =>
    el.evaluate((node) => node.getBoundingClientRect().width);
  expect(await width(long)).toBeLessThanOrEqual(612);
  expect(await width(long)).toBeGreaterThan(580);
  expect(await width(short)).toBeLessThan(140);
  for (const bubble of [short, long]) {
    await expect(bubble).not.toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
    await bubble.hover();
    const distance = await bubble.evaluate(
      (node) =>
        node
          .closest("article")!
          .querySelector('[aria-label="引用助理消息"]')!
          .getBoundingClientRect().left - node.getBoundingClientRect().right,
    );
    expect(distance).toBeGreaterThanOrEqual(-1);
    expect(distance).toBeLessThanOrEqual(8);
  }
  await page.mouse.move(1, 1);
  await page.screenshot({
    path: test.info().outputPath("bubbles-light.png"),
    animations: "disabled",
  });
  const light = await long.evaluate(
    (node) => getComputedStyle(node).backgroundColor,
  );
  await page.getByLabel("切换主题").click();
  await expect(long).not.toHaveCSS("background-color", light);
  await page.getByLabel("收起侧栏").click();
  await expect(page.locator("main header")).toHaveCSS("width", "1920px");
  await expect(long).toHaveCSS("width", "612px");
  await page.screenshot({
    path: test.info().outputPath("bubbles-dark.png"),
    animations: "disabled",
  });
  await page.setViewportSize({ width: 375, height: 800 });
  expect(await width(long)).toBeLessThanOrEqual(300);
  expect(await log.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(
    true,
  );
  await page.screenshot({
    path: test.info().outputPath("bubbles-mobile.png"),
    animations: "disabled",
  });
});

test("sidebar reflows continuously and new replies fade into safe Markdown", async ({
  page,
}) => {
  await register(page);
  const bar = page.locator("main header");
  const slide = async (label: string) =>
    page
      .getByRole("button", { name: label, exact: true })
      .evaluate(async (button) => {
        const header = document.querySelector("main header")!;
        const start = performance.now();
        const left = () => header.getBoundingClientRect().left;
        const positions = [left()];
        (button as HTMLElement).click();
        while (performance.now() - start < 450) {
          await new Promise(requestAnimationFrame);
          positions.push(left());
          for (const icon of document.querySelectorAll(
            "aside [aria-label=收起侧栏] svg, header [aria-label=打开侧栏] svg, header [aria-label=切换主题] svg",
          )) {
            const box = icon.getBoundingClientRect();
            if (box.height && Math.abs(box.top + box.height / 2 - 32) > 1)
              throw new Error("顶部图标偏离中心线");
          }
        }
        return positions;
      });
  for (const [label, from, to] of [
    ["收起侧栏", 264, 0],
    ["打开侧栏", 0, 264],
  ] as const) {
    const frames = await slide(label);
    expect(frames[0]).toBe(from);
    expect(frames.at(-1)).toBe(to);
    expect(frames.some((x) => x > 0 && x < 264)).toBe(true);
    for (let i = 1; i < frames.length; i++)
      expect((frames[i] - frames[i - 1]) * (to - from)).toBeGreaterThanOrEqual(
        0,
      );
  }
  await page.setViewportSize({ width: 375, height: 760 });
  await page.getByLabel("收起侧栏").click();
  await expect(bar).toHaveCSS("width", "375px");
  const text = [
    "开场",
    "",
    "## 周末计划",
    "",
    "**建议**先休息。",
    "",
    "- 散步",
    "- 阅读",
    "",
    "[详情](https://example.com) [危险](javascript:alert(1))",
    "",
    "![图片](https://example.com/avatar.png)",
    "",
    "<script>throw 1</script>",
    "",
    "| 日期 | 内容 |",
    "|---|---|",
    "| 周六 | 读书 |",
    "",
    "~~~js",
    "const text = '" + "a".repeat(120) + "'",
    "~~~",
  ].join("\n");
  const input = page.getByRole("textbox", { name: "消息" });
  const log = page.getByRole("log");
  await input.fill(text);
  await page.getByLabel("发送", { exact: true }).click();
  await expect(log.getByRole("status", { name: "正在输入" })).toBeVisible();
  const body = log.locator(".reply-markdown").last();
  const opacity = await log.evaluate(async (el) => {
    const start = performance.now();
    while (performance.now() - start < 4000) {
      const heading = el.querySelector("h2");
      if (heading)
        return getComputedStyle(
          heading.closest(".reply-markdown")!.parentElement!,
        ).opacity;
      await new Promise(requestAnimationFrame);
    }
    return "1";
  });
  expect(Number(opacity)).toBeLessThan(1);
  await expect(body.locator("strong")).toHaveText("建议");
  await expect(body.locator("li")).toHaveCount(2);
  await expect(body.locator("table")).toContainText("读书");
  await expect(body.locator("pre code")).toContainText("const text");
  await expect(body.locator("a")).toHaveCount(1);
  await expect(body.locator("script,img")).toHaveCount(0);
  await expect(log.getByText(/## 周末计划/)).toHaveCount(1);
  await expect(body.locator("..")).toHaveCSS("opacity", "1");
  await input.fill("第一行\n第二行\n第三行");
  await expect
    .poll(async () =>
      body.evaluate(
        (el) =>
          el.getBoundingClientRect().bottom <=
          el
            .closest("main")!
            .querySelector(".chat-composer form")!
            .getBoundingClientRect().top,
      ),
    )
    .toBe(true);
  await input.clear();
  expect(await log.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(
    true,
  );
  await page.screenshot({
    path: test.info().outputPath("markdown.png"),
    animations: "disabled",
  });
  await page.reload();
  await expect(page.getByRole("heading", { name: "周末计划" })).toBeVisible();
  await expect(body.locator("..")).not.toHaveClass(/overflow-clip/);
});

test("reset clears the account assistant and repeats onboarding once", async ({
  page,
}) => {
  await register(page);
  const click = (name: string) =>
    page.getByRole("button", { name, exact: true }).click();
  await click("新建旁聊");
  await expect(
    page.getByRole("button", { name: "新旁聊", exact: true }),
  ).toBeVisible();
  await click("设置");
  await click("个人资料");
  await page.getByLabel("你的称呼").fill("未保存的昵称");
  await click("重置夸夸");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.goBack();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await page.goForward();
  await expect(page.getByLabel("你的称呼")).toHaveValue("未保存的昵称");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await click("放弃更改");
  await click("重置夸夸");
  await expect(page.getByText(/模型密钥会保留/)).toBeVisible();
  await click("取消");
  await expect(page.getByLabel("你的称呼")).toHaveValue("小明");
  await click("重置夸夸");
  await click("确认重置");
  await expect(page).toHaveURL("/");
  await expect(page.getByLabel("你的称呼")).toHaveValue("");
  await guide(page, true);
  await expect(
    page.getByRole("button", { name: "新旁聊", exact: true }),
  ).toHaveCount(0);
  await expect(page.getByRole("log").locator("article")).toHaveCount(1);
});

test("agent badge cycles at rest and opens a personal introduction", async ({
  page,
}) => {
  await register(page);
  const badge = page.getByRole("button", { name: "查看夸夸的简介" });
  await expect(badge).toContainText("等你开口");
  await badge.click();
  const panel = page.getByRole("dialog");
  await expect(panel).toContainText("小明的私人助理");
  await expect(panel).toContainText("简洁直接");
  await expect(panel).toContainText("preview-chat");
  await page.screenshot({
    path: test.info().outputPath("intro.png"),
    animations: "disabled",
  });
  await panel.getByText("编辑名字与沟通偏好").click();
  await expect(
    page.getByRole("main", { name: "设置" }).getByLabel("助理名字"),
  ).toHaveValue("夸夸");
  await page.keyboard.press("Escape");
  await page.clock.install();
  await page.reload();
  await expect(badge).toContainText("等你开口");
  await page.clock.fastForward(21000);
  await expect(badge).toContainText("发会儿呆");
  await page.getByRole("textbox", { name: "消息" }).fill("一起聊聊");
  const thinking = page.waitForFunction(
    (button) => button.textContent?.includes("思考中"),
    await badge.elementHandle(),
  );
  await page.getByLabel("发送", { exact: true }).click();
  await thinking;
  await expect(page.getByRole("log")).toContainText("收到：一起聊聊");
  await expect(badge).toContainText("发会儿呆");
});

test("SSE delivers model phases without polling and restores an active chat", async ({
  page,
}) => {
  await register(page);
  const badge = page.getByRole("button", { name: "查看夸夸的简介" });
  await expect(badge).toContainText("等你开口");
  const calls: string[] = [];
  page.on("request", (req) => {
    if (
      req.method() === "GET" &&
      /api\/(history|conversations)/.test(req.url())
    )
      calls.push(req.url());
  });
  await page.getByRole("textbox", { name: "消息" }).fill("SSE测试");
  await page.getByLabel("发送", { exact: true }).click();
  for (const state of [
    "等待模型",
    "思考中",
    "准备工具",
    "处理笔记",
    "正在回复",
  ])
    await expect(badge).toContainText(state);
  expect(calls).toHaveLength(0);
  await expect(page.getByRole("log")).toContainText("收到：SSE测试");
  const response = page.waitForResponse((r) => r.url().endsWith("/api/events"));
  await page.getByRole("textbox", { name: "消息" }).fill("SSE测试");
  await page.getByLabel("发送", { exact: true }).click();
  await expect(badge).toContainText("等待模型");
  await page.reload();
  expect((await response).headers()["content-type"]).toContain(
    "text/event-stream",
  );
  await expect(badge).toContainText("处理笔记");
  await expect(page.getByText("收到：SSE测试", { exact: true })).toHaveCount(2);
  await expect(badge).toContainText("等你开口");
});

test("subscription time persists", async ({ page }) => {
  await register(page);
  const click = (name: string) =>
    page.getByRole("button", { name, exact: true }).click();
  await click("设置");
  await click("信息订阅");
  await page.getByLabel("推送方式").selectOption("fixed");
  await page.getByLabel("推送时间").fill("18:15");
  await click("保存订阅设置");
  await expect(page.getByText("已保存", { exact: true })).toBeVisible();
  await page.reload();
  await expect(page).toHaveURL("/settings");
  await click("信息订阅");
  await expect(page.getByLabel("推送时间")).toHaveValue("18:15");
});

async function askAboutPage(page: Page, text: string) {
  const sent = page.waitForRequest((req) => req.url().endsWith("/api/chat"));
  await page.getByRole("textbox", { name: "消息" }).fill(text);
  await page.getByRole("button", { name: "发送", exact: true }).click();
  const data = (await sent).postDataJSON();
  await expect(
    page.getByRole("log").getByText("收到：" + text, { exact: true }),
  ).toBeVisible();
  return data.page_context;
}

test("quote individual messages, cancel, reload, jump and use mobile menu", async ({
  page,
}) => {
  await register(page);
  await askAboutPage(page, "来源");
  const source = page.getByRole("log").locator("article").last();
  await source.getByLabel("引用我的消息", { exact: true }).focus();
  await source.getByLabel("引用我的消息", { exact: true }).press("Enter");
  await expect(page.locator("form")).toContainText("来源");
  await page.getByLabel("取消引用").click();
  await source.hover();
  await source.getByLabel("引用助理消息", { exact: true }).click();
  await expect(page.locator("form")).toContainText("收到：来源");
  const seq = Number(await source.getAttribute("data-seq"));
  const state = await askAboutPage(page, "解释一下");
  expect(state.quoted_message).toEqual({ seq, role: "assistant" });
  await page.reload();
  await page.getByLabel("跳转到引用消息").click();
  await expect(
    page.locator(`[data-seq="${seq}"] [data-message-role=assistant]`),
  ).toBeInViewport();
  await page.setViewportSize({ width: 375, height: 760 });
  await page.getByLabel("收起侧栏").click();
  await page.getByLabel("消息操作", { exact: true }).last().click();
  await page.getByRole("button", { name: "引用", exact: true }).click();
  await expect(page.locator("form")).toContainText("解释一下");
});

test("image upload and preview", async ({ page }) => {
  await register(page);
  await page.getByLabel("上传附件").setInputFiles("src/kuakua.webp");
  await page.getByLabel("发送", { exact: true }).click();
  await page.getByRole("button", { name: "预览", exact: true }).click();
  await expect
    .poll(() =>
      page
        .getByRole("dialog")
        .locator("img")
        .evaluate((el) => (el as HTMLImageElement).naturalWidth),
    )
    .toBe(288);
  await page.keyboard.press("Escape");
  const state = await askAboutPage(page, "上张图片");
  expect(state.last_preview.version).toBe(1);
  expect(state.last_preview.file_id).toBeTruthy();
  expect(
    state.visible_messages.some((r: { role: string }) => r.role === "user"),
  ).toBeTruthy();
  expect(state.activity).toBeTruthy();
  expect((await askAboutPage(page, "继续")).last_preview).toBeUndefined();
});

test("Office previews, sheets and editable downloads", async ({ page }) => {
  test.skip(!process.env.OFFICE_RENDER_URL, "Requires isolated renderer");
  test.setTimeout(90000);
  await register(page);
  await page.getByRole("textbox", { name: "消息" }).fill("办公文件验收");
  await page.getByLabel("发送", { exact: true }).click();
  const previews = page.getByRole("button", { name: "预览", exact: true });
  await expect(previews).toHaveCount(3, { timeout: 55000 });
  for (let n = 0; n < 3; n++) {
    await previews.nth(n).click();
    const panel = page.getByRole("dialog");
    if (n === 2) {
      await expect(panel.getByText("一月")).toBeVisible();
      await panel.getByText("打印与图表预览").click();
    }
    if (n === 1) await panel.getByLabel("跳至第 2 页").click();
    await expect
      .poll(() =>
        panel
          .locator("img")
          .last()
          .evaluate((el) => (el as HTMLImageElement).naturalWidth),
      )
      .toBeGreaterThan(300);
    const downloading = page.waitForEvent("download");
    await panel.getByText("下载", { exact: true }).click();
    expect((await downloading).suggestedFilename()).toMatch(
      /\.(docx|pptx|xlsx)$/,
    );
    await page.keyboard.press("Escape");
    const view = await askAboutPage(page, "看第" + n + "个文件");
    expect(view.last_preview.page).toBe(n === 1 ? 2 : 1);
  }
  await previews.nth(2).click();
  const panel = page.getByRole("dialog");
  if (await panel.getByText("工作表", { exact: true }).isVisible())
    await panel.getByText("工作表", { exact: true }).click();
  await expect(panel.getByText("一月")).toBeVisible();
  await page.keyboard.press("Escape");
  expect((await askAboutPage(page, "表格")).last_preview).toMatchObject({
    sheet: 1,
    start: 1,
    col: 1,
  });
});

test("inspect only opt-in requests", async ({ page }) => {
  await register(page);
  const click = (name: string) =>
    page.getByRole("button", { name, exact: true }).click();
  await expect(page.getByText("查看上下文")).toHaveCount(0);
  await click("设置");
  await click("开发者选项");
  const toggle = page.getByRole("switch", { name: "上下文检查器" });
  await toggle.click();
  await expect(toggle).toBeChecked();
  await page.keyboard.press("Escape");
  await page.getByRole("textbox", { name: "消息" }).fill("test trace");
  await click("发送");
  await click("查看上下文");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("preview");
  await dialog.locator("summary").first().click();
  await expect(dialog.getByText("发送时的页面", { exact: true })).toBeVisible();
  await expect(dialog).toContainText("visible_messages");
});

test("pending forget never announces completion", async ({ page }) => {
  await register(page);
  await page.route("**/api/chat", (route) =>
    route.fulfill({ json: { forgotten: true, forget_pending: true } }),
  );
  await page.route("**/api/history*", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), pending_forgets: 1 },
    });
  });
  const input = page.getByRole("textbox", { name: "消息" });
  await input.fill("忘掉复习时间");
  await input.press("Enter");
  await expect(page.getByText(/助理暂时不能引用/)).toBeVisible();
  await expect(page.getByText("已处理遗忘请求")).toHaveCount(0);
  await page.unrouteAll({ behavior: "wait" });
});

test.describe("统一模型", () => {
  test.use({ baseURL: "http://127.0.0.1:18767" });
  for (const mode of ["fallback", "separate"] as const)
    test("统一向量验证失败后使用个人密钥 " + mode, async ({ page }) => {
      await page.route("**/api/settings/EMBEDDING/test", (route) =>
        route.fulfill({ status: 400, json: { error: "统一密钥无效" } }),
      );
      await register(page, mode + "@example.com", mode);
    });
  test("引导、命名、聊天和设置直达", async ({ page }) => {
    const tests: string[] = [];
    page.on("request", (req) => {
      if (req.url().endsWith("/test")) tests.push(req.url());
    });
    await register(page, "site@example.com", "site");
    await page
      .getByRole("group", { name: "给助理取名" })
      .getByRole("button", { name: "夸夸" })
      .click();
    await expect(page.getByText("我喜欢夸夸这个名字！")).toBeVisible();
    await page.getByRole("textbox", { name: "消息" }).fill("站点测试");
    await page.getByLabel("发送", { exact: true }).click();
    await expect(page.getByText("收到：站点测试")).toBeVisible();
    await page.goto("/settings");
    await page.reload();
    const panel = page.getByRole("main", { name: "设置" });
    const nav = panel.getByRole("navigation");
    await expect(nav.getByRole("button", { name: /模型|意图/ })).toHaveText([
      "大模型",
      "嵌入模型",
      "重排模型",
    ]);
    await expect(panel.getByText(/意图识别|意图分类/)).toHaveCount(0);
    await panel.getByRole("button", { name: "大模型" }).click();
    await expect(panel.getByText("site-vision")).toBeVisible();
    await expect(
      panel.getByText("统一模型", { exact: true }).first(),
    ).toBeVisible();
    expect(tests).toHaveLength(2);
    await panel.getByRole("button", { name: /嵌入/ }).click();
    await panel.getByLabel("千问按量 Embedding Key").fill("private-test");
    await panel.getByRole("button", { name: "验证并保存" }).click();
    const restore = panel.getByRole("button", { name: "恢复统一模型" });
    await expect(restore).toBeVisible();
    page.once("dialog", (d) => d.accept());
    await restore.click();
    await expect(restore).toHaveCount(0);
    await expect(panel.getByText("已恢复统一模型")).toBeVisible();
    await panel.getByRole("button", { name: "返回聊天" }).click();
    await page.getByRole("textbox", { name: "消息" }).fill("SSE测试");
    await page.getByLabel("发送", { exact: true }).click();
    await page.getByRole("button", { name: "设置", exact: true }).click();
    await expect(panel).toBeVisible();
    await page.goBack();
    await expect(page.getByRole("log")).toContainText("收到：SSE测试", {
      timeout: 10000,
    });
  });
});

test("provider connection changes invalidate only stale model lists", async ({
  page,
}) => {
  test.setTimeout(60000);
  await register(page);
  const panel = page.getByRole("main", { name: "设置" });
  const click = (name: string) =>
    panel.getByRole("button", { name, exact: name === "保存" }).click();
  const picker = panel.getByRole("combobox", { name: "选择模型" });
  const provider = panel.getByRole("combobox", { name: "服务商", exact: true });
  const pick = async (id: string) => {
    await picker.click();
    await pickFromOpen(id);
  };
  await page.route("**/api/providers/detect", (route) => {
    const { url } = route.request().postDataJSON();
    const name = url.includes(".151")
      ? "fresh-a"
      : url.includes(".149")
        ? "other-b"
        : "old-a";
    return route.fulfill({ json: { models: [name] } });
  });
  await page.getByRole("button", { name: "设置", exact: true }).click();
  await click("DeepSeek");
  await panel.getByLabel("API Key").fill("synthetic-b");
  await panel.getByLabel("API 地址").fill("https://198.18.1.149");
  await click("保存");
  await click("大模型");
  await click("检测模型列表");
  await pick("typed-chat");
  await click("重排模型");
  await provider.selectOption({ label: "百炼" });
  await click("检测模型列表");
  await pick("typed-rerank");
  await panel.getByLabel("重排协议").selectOption("bge");
  await provider.selectOption({ label: "DeepSeek" });
  await click("检测模型列表");
  await pick("typed-b");
  await click("服务商管理");
  await panel.getByRole("button", { name: /百炼.*198/ }).click();
  await panel.getByLabel("API 地址").fill("https://198.18.1.151");
  await click("保存");
  await expect(panel.getByRole("alert")).toContainText("新的服务地址");
  await click("大模型");
  await picker.click();
  await page.getByRole("option", { name: "old-a" }).click();
  await pick("typed-chat");
  await click("服务商管理");
  await panel.getByLabel("API Key").fill("synthetic-a");
  await panel.getByLabel("接口协议").selectOption("openai-responses");
  await expect(panel.getByLabel("API Key")).toHaveValue("synthetic-a");
  await click("检测模型列表");
  await expect(panel.getByRole("status")).toContainText("1 个模型");
  await click("保存");
  await click("重排模型");
  await expect(picker).toContainText("typed-b");
  await picker.click();
  await page.getByRole("option", { name: "other-b" }).click();
  await provider.selectOption({ label: "百炼" });
  await expect(panel.getByLabel("重排协议")).toHaveValue("bge");
  for (const [group, typed] of [
    ["RERANK", "typed-rerank"],
    ["LLM", "typed-chat"],
  ]) {
    if (group === "LLM") await click("大模型");
    await expect(picker).toContainText(typed);
    await picker.click();
    await expect(page.getByRole("option", { name: "old-a" })).toHaveCount(0);
    await expect(page.getByRole("option", { name: "fresh-a" })).toBeVisible();
    await pickFromOpen(typed);
    const sent = page.waitForRequest("**/api/settings/" + group);
    await click("保存");
    expect((await sent).postDataJSON()).not.toHaveProperty("models");
    await expect(panel.getByRole("status")).toHaveText("已保存");
  }
  const catalog = page.waitForResponse("**/api/providers");
  await page.reload();

  const rows = (await (await catalog).json()).providers;
  expect(rows).toContainEqual(
    expect.objectContaining({ name: "百炼", models: ["fresh-a"] }),
  );
  async function pickFromOpen(id: string) {
    await page.getByPlaceholder("搜索或输入模型 ID…").fill(id);
    await page.getByRole("option", { name: new RegExp(id) }).click();
  }
});
