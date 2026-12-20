import { test, expect, type Page } from "@playwright/test";

async function login(page: Page) {
  await page.route("https://challenges.cloudflare.com/**", (route) =>
    route.fulfill({
      contentType: "application/javascript",
      body: "window.turnstile={render:(_,opts)=>{opts.callback('test');return 'widget'},reset:()=>{},remove:()=>{}}",
    }),
  );
  await page.goto("/login");
  await page
    .getByPlaceholder("name@example.com")
    .fill("test-" + Date.now() + "@example.com");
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
  await page.keyboard.press("Escape");
  await page.reload();
  await expect(page.getByText("test-model")).toBeVisible();
  await page.getByRole("button", { name: "设置", exact: true }).click();
  await panel.getByRole("button", { name: "账号" }).click();
  await panel.getByRole("button", { name: "退出登录" }).click();
  await expect(page).toHaveURL("/login");
});
