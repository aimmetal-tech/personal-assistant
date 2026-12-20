import { test, expect, type Page } from "@playwright/test";

async function login(
  page: Page,
  email = "test-" + Date.now() + "@example.com",
) {
  await page.route("https://challenges.cloudflare.com/**", (route) =>
    route.fulfill({
      contentType: "application/javascript",
      body: "window.turnstile={render:(_,opts)=>{opts.callback('test');return 'widget'},reset:()=>{},remove:()=>{}}",
    }),
  );
  await page.goto("/login");
  await page.getByPlaceholder("name@example.com").fill(email);
  await page.getByRole("button", { name: "发送验证码" }).click();
  const otp = await page.getByRole("status").innerText();
  await page.getByLabel("邮箱验证码").fill(otp.match(/[0-9]{6}/)![0]);
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await expect(page).toHaveURL("/");
}

test("register, edit independent drafts, bind a model and revoke session", async ({
  page,
}) => {
  await login(page);
  await page.getByRole("button", { name: "设置", exact: true }).click();
  const panel = page.getByRole("dialog");
  await expect(panel.getByText("有未保存的更改")).toHaveCount(0);
  await panel.getByRole("button", { name: "DeepSeek" }).click();
  await panel.getByLabel("API 地址").fill("https://1.1.1.1");
  await panel.getByLabel("API Key").fill("test-only");
  await page.route("**/api/providers/detect", (r) =>
    r.fulfill({ json: { models: ["abc", "test-model"] } }),
  );
  await panel.getByText("检测模型列表").click();
  await expect(panel.getByRole("status")).toContainText("2 个模型");
  await panel.getByRole("button", { name: "记忆管理" }).click();
  await panel.getByRole("switch").click();
  await panel.getByRole("button", { name: "保存", exact: true }).click();
  await expect(panel.getByText("有未保存的更改")).toBeVisible();
  await panel.getByRole("button", { name: "服务商管理" }).click();
  await expect(panel.getByLabel("API Key")).toHaveValue("test-only");
  await panel.getByRole("button", { name: "保存", exact: true }).click();
  await expect(panel.getByText("有未保存的更改")).toHaveCount(0);
  await panel.getByRole("button", { name: "大模型" }).click();
  await panel.locator("select").selectOption({ label: "DeepSeek" });
  await panel.getByRole("combobox", { name: "选择模型" }).click();
  await page.getByPlaceholder("搜索或输入模型 ID…").fill("test-model");
  await page.getByRole("option", { name: "test-model" }).click();
  await panel.getByRole("button", { name: "保存", exact: true }).click();
  await expect(panel.getByText("已配置")).toBeVisible();
  await panel.getByText("检测模型列表").click();
  await expect(panel.getByRole("status")).toContainText("2 个模型");
  await expect(panel.getByText("有未保存的更改")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await page.reload();
  await expect(page.getByText("test-model")).toBeVisible();
  await page.getByRole("button", { name: "设置", exact: true }).click();
  await panel.getByRole("button", { name: "账号" }).click();
  await panel.getByRole("button", { name: "退出登录" }).click();
  await expect(page).toHaveURL("/login");
});

test("navigate a thousand real turns without mounting the full timeline", async ({
  page,
}) => {
  await login(page, "history@example.com");
  const log = page.getByRole("log");
  await expect(log.locator('[data-seq="1000"]')).toBeInViewport();
  expect(await log.locator("article").count()).toBeLessThan(35);
  const archive = page.getByLabel("历史记录");
  await archive.evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  await expect
    .poll(() => archive.evaluate((el) => el.scrollHeight))
    .toBeGreaterThan(6000);
  await archive.evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  await archive.getByText("2026-01-02").click();
  await expect(log.locator('[data-seq="11"]')).toBeInViewport();
  await log.evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  await expect(log.locator('[data-seq="60"]')).toBeInViewport();
  const newer = log.locator('[data-seq="61"]');
  await expect(newer).toBeAttached();
  await log.evaluate((el) => el.scrollBy(0, 220));
  await expect(newer).toBeInViewport();
  await page.getByText("回到最新").click();
  await expect(log.locator('[data-seq="1000"]')).toBeInViewport();
  await log.evaluate((el) => {
    el.scrollTop = 70;
  });
  const older = log.locator('[data-seq="950"]');
  await expect(older).toBeAttached();
  await expect(log.locator('[data-seq="951"]')).toBeInViewport();
  await log.evaluate((el) => {
    el.scrollBy(0, -180);
  });
  await expect(older).toBeInViewport();
  expect(await log.locator("article").count()).toBeLessThan(35);
});

test("mobile navigation, themes and draft warning", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 760 });
  await login(page);
  await page.getByLabel("切换主题").click();
  await expect(page.locator("html")).toHaveClass(/dark/);
  await page.getByLabel("打开侧栏").click();
  await page.getByRole("button", { name: "设置", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "自定义" }).click();
  await dialog.getByLabel("服务商名称").fill("测试");
  await expect(dialog.getByText("有未保存的更改")).toBeVisible();
  page.once("dialog", (d) => d.dismiss());
  await page.keyboard.press("Escape");
  await expect(dialog).toBeVisible();
  await dialog.getByText("放弃更改").click();
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
  await page.reload();
  await expect(page.locator("html")).toHaveClass(/dark/);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(375);
});
