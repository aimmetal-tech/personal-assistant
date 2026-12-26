import { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  ArrowRight,
  CheckCircle2,
  LoaderCircle,
  Mail,
  Moon,
  Sun,
} from "lucide-react";
import {
  InputOTP,
  InputOTPGroup,
  InputOTPSlot,
} from "@/components/ui/input-otp";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Plane } from "../Plane";
import { api, type DTO, message } from "@/api/client";
import { useTheme } from "@/lib/theme";

declare global {
  interface Window {
    turnstile?: {
      render: (el: HTMLElement, opts: Record<string, unknown>) => string;
      remove: (id: string) => void;
      reset: (id: string) => void;
    };
  }
}
export default function Login() {
  const { setTheme } = useTheme();
  const [register, setRegister] = useState(false);
  const [password, setPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [email, mail] = useState(""),
    [code, write] = useState(""),
    [error, fail] = useState("");
  const [verify, next] = useState(false),
    [busy, wait] = useState(false),
    [token, issue] = useState("");
  const [remaining, count] = useState(0),
    [preview, sample] = useState("");
  const challenge = useRef<HTMLDivElement>(null),
    widget = useRef("");
  useEffect(() => {
    if (!register) return;
    let active = true;
    const script = document.createElement("script");
    async function start() {
      const { siteKey } = await api<DTO["AuthConfigDTO"]>("auth/config");
      if (!active) return;
      script.src =
        "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
      script.onerror = () => fail("验证组件加载失败，请刷新重试");
      script.onload = () => {
        if (!challenge.current || !active) return;
        widget.current = window.turnstile!.render(challenge.current, {
          sitekey: siteKey,
          size: "flexible",
          theme: "auto",
          callback: (value: string) => {
            issue(value);
            fail((old) => (old === "人机验证失败，请刷新重试" ? "" : old));
          },
          "expired-callback": () => issue(""),
          "error-callback": () => {
            issue("");
            fail("人机验证失败，请刷新重试");
          },
        });
      };
      document.head.append(script);
    }
    start().catch((e) => fail(message(e)));
    return () => {
      active = false;
      if (widget.current) window.turnstile?.remove(widget.current);
      widget.current = "";
      script.remove();
    };
  }, [register]);
  useEffect(() => {
    if (!remaining) return;
    const t = setTimeout(() => count(remaining - 1), 1000);
    return () => clearTimeout(t);
  }, [remaining]);
  function reset() {
    issue("");
    write("");
    fail("");
    next(false);
    sample("");
    setPassword("");
    setConfirmation("");
    if (widget.current) window.turnstile?.reset(widget.current);
  }
  const passwordsMismatch = confirmation !== "" && password !== confirmation;
  const passwordLength = [...password].length;
  const canSubmit = register
    ? verify
      ? code.length === 6 &&
        passwordLength >= 15 &&
        passwordLength <= 128 &&
        password === confirmation
      : !!token && !!email.trim()
    : !!email.trim() && !!password;
  async function submit() {
    fail("");
    wait(true);
    try {
      if (!register) {
        await api<DTO["SessionDTO"]>("auth/login", {
          email,
          password,
        } satisfies DTO["LoginDTO"]);
        location.replace(
          new URLSearchParams(location.search).get("next") === "settings"
            ? "/settings"
            : "/",
        );
      } else if (verify) {
        await api<DTO["SessionDTO"]>("auth/register", {
          email,
          code,
          password,
        } satisfies DTO["RegisterDTO"]);
        location.replace(
          new URLSearchParams(location.search).get("next") === "settings"
            ? "/settings"
            : "/",
        );
      } else {
        const r = await api<DTO["SentDTO"] & { preview?: string }>(
          "auth/send-code",
          {
            email,
            token,
          } satisfies DTO["SendCodeDTO"],
        );
        sample(r.preview ?? "");
        count(60);
        next(true);
      }
    } catch (e) {
      if (register && !verify) reset();
      fail(message(e));
    } finally {
      wait(false);
    }
  }
  return (
    <main className="login-screen min-h-dvh relative flex flex-col">
      <header className="flex justify-between items-center px-5 sm:px-10 py-5">
        <div className="flex gap-2 items-center font-semibold text-xl">
          <Plane />
          夸夸
        </div>
        <Button
          size="icon"
          variant="ghost"
          aria-label="切换主题"
          onClick={() =>
            setTheme(
              document.documentElement.classList.contains("dark")
                ? "light"
                : "dark",
            )
          }
        >
          <Moon className="dark:hidden" />
          <Sun className="hidden dark:block" />
        </Button>
      </header>
      <div className="m-auto px-3 pb-16 w-full max-w-[456px]">
        <motion.form
          initial={{ opacity: 0, y: 10 }}
          animate={{ opacity: 1, y: 0 }}
          className="p-6 sm:p-10 bg-background shadow-[0_20px_80px_-32px_#38409b40] rounded-[28px] border"
          onSubmit={(e) => {
            e.preventDefault();
            if (!busy && canSubmit) void submit();
          }}
        >
          <div className="relative flex justify-center h-[92px]">
            <svg
              viewBox="0 0 210 92"
              className="absolute h-full"
              fill="none"
              aria-hidden="true"
            >
              <path
                d="M4 65Q41 74 49 47C55 25 28 31 41 52Q57 76 94 50"
                stroke="#96a1ee"
                strokeWidth="1.8"
                strokeDasharray="4 5"
                strokeLinecap="round"
              />
              <circle cx="110" cy="45" r="42" fill="var(--hover)" />
              <path
                d="M67 6q1 10 10 11-9 1-10 11-1-10-10-11 9-1 10-11M157 52q1 8 9 9-8 1-9 9-1-8-9-9 8-1 9-9"
                fill="#f6b84d"
              />
              <circle cx="169" cy="34" r="3" fill="#818cf8" />
            </svg>
            <div className="relative left-2.5 top-1.5">
              {verify ? (
                <Mail className="size-12 mt-4 mr-2 text-indigo-500" />
              ) : (
                <Plane size={75} />
              )}
            </div>
          </div>
          <AnimatePresence mode="wait">
            <motion.div
              key={register ? String(verify) : "login"}
              initial={{ opacity: 0, y: 4 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -4 }}
            >
              <h1 className="text-center font-semibold text-[26px] mt-4 mb-6">
                {verify
                  ? "验证邮箱并设置密码"
                  : register
                    ? "注册或设置密码"
                    : "登录夸夸"}
              </h1>
              {verify ? (
                <div className="grid justify-items-center gap-4">
                  <p className="text-muted-foreground break-all">{email}</p>
                  <input
                    type="hidden"
                    name="email"
                    autoComplete="username"
                    value={email}
                  />
                  <InputOTP
                    aria-label="邮箱验证码"
                    maxLength={6}
                    value={code}
                    autoFocus
                    autoComplete="one-time-code"
                    pattern="^[0-9]+$"
                    onChange={write}
                  >
                    <InputOTPGroup className="gap-1.5">
                      {Array.from({ length: 6 }, (_, i) => (
                        <InputOTPSlot
                          key={i}
                          index={i}
                          className="border rounded-lg w-[min(11vw,46px)] h-12 text-lg"
                        />
                      ))}
                    </InputOTPGroup>
                  </InputOTP>
                  <div
                    className="flex gap-1.5 items-center text-muted-foreground text-sm"
                    role="status"
                  >
                    <CheckCircle2 size={15} />
                    {preview
                      ? "本机测试验证码 " + preview
                      : "验证码已发送，5 分钟内有效"}
                  </div>
                </div>
              ) : (
                <label className="field">
                  邮箱地址
                  <div className="relative">
                    <Mail
                      size={17}
                      className="absolute top-3 left-3 text-muted-foreground"
                    />
                    <Input
                      className="pl-10 rounded-xl"
                      required
                      type="email"
                      name="email"
                      autoComplete="username"
                      placeholder="name@example.com"
                      value={email}
                      disabled={busy}
                      onChange={(e) => mail(e.target.value)}
                    />
                  </div>
                </label>
              )}
              {(!register || verify) && (
                <div className="mt-4">
                  <label className="field">
                    {register ? "新密码" : "密码"}
                    <Input
                      className="rounded-xl"
                      required
                      type="password"
                      name="password"
                      autoComplete={
                        register ? "new-password" : "current-password"
                      }
                      aria-describedby={
                        register ? "new-password-hint" : undefined
                      }
                      value={password}
                      disabled={busy}
                      onChange={(e) => setPassword(e.target.value)}
                    />
                  </label>
                  {register && (
                    <p
                      id="new-password-hint"
                      className="mt-1 text-xs text-muted-foreground"
                    >
                      15 至 128 个字符
                    </p>
                  )}
                </div>
              )}
              {verify && (
                <div className="mt-4">
                  <label className="field">
                    确认密码
                    <Input
                      className="rounded-xl"
                      required
                      type="password"
                      name="password-confirmation"
                      autoComplete="new-password"
                      aria-invalid={passwordsMismatch}
                      aria-describedby={
                        passwordsMismatch
                          ? "password-confirmation-error"
                          : undefined
                      }
                      value={confirmation}
                      disabled={busy}
                      onChange={(e) => setConfirmation(e.target.value)}
                    />
                  </label>
                  {passwordsMismatch && (
                    <p
                      id="password-confirmation-error"
                      role="status"
                      className="mt-1 text-sm text-destructive"
                    >
                      两次输入的密码不一致
                    </p>
                  )}
                </div>
              )}
            </motion.div>
          </AnimatePresence>
          {register && (
            <div ref={challenge} hidden={verify} className="mt-4 min-h-16" />
          )}
          {error && (
            <div role="alert" className="text-destructive mt-3">
              {error}
            </div>
          )}
          <Button
            type="submit"
            className="mt-5 w-full h-11 rounded-xl"
            disabled={busy || !canSubmit}
          >
            {busy ? <LoaderCircle className="animate-spin" /> : null}
            {!register ? "登录" : verify ? "设置密码并登录" : "发送验证码"}
            <ArrowRight />
          </Button>
          {verify && (
            <div className="flex justify-between mt-4">
              <Button
                disabled={busy}
                variant="ghost"
                onClick={reset}
                type="button"
              >
                更换邮箱
              </Button>
              <Button
                disabled={busy || remaining > 0}
                type="button"
                variant="ghost"
                onClick={reset}
              >
                {remaining ? remaining + " 秒后重发" : "重新验证并发送"}
              </Button>
            </div>
          )}
          <Button
            className="mt-2 w-full"
            type="button"
            variant="ghost"
            disabled={busy}
            onClick={() => {
              if (register) {
                issue("");
                write("");
                next(false);
                sample("");
              }
              setPassword("");
              setConfirmation("");
              fail("");
              setRegister(!register);
            }}
          >
            {register ? "返回登录" : "注册或设置密码"}
          </Button>
        </motion.form>
      </div>
    </main>
  );
}
