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
import { api, message } from "@/lib/api";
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
    let active = true;
    const script = document.createElement("script");
    async function start() {
      const { siteKey } = await api<{ siteKey: string }>("auth/config");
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
      script.remove();
    };
  }, []);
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
    window.turnstile?.reset(widget.current);
  }
  async function submit() {
    fail("");
    wait(true);
    try {
      if (verify) {
        await api("auth/verify", { email, code });
        location.replace("/");
      } else {
        const r = await api<{ preview?: string }>("auth/send-code", {
          email,
          token,
        });
        sample(r.preview ?? "");
        count(60);
        next(true);
      }
    } catch (e) {
      if (!verify) reset();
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
            if (!busy && (verify ? code.length === 6 : token)) void submit();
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
              key={String(verify)}
              initial={{ opacity: 0, y: 4 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -4 }}
            >
              <h1 className="text-center font-semibold text-[26px] mt-4 mb-2">
                {verify ? "输入验证码" : "登录夸夸"}
              </h1>
              <p className="text-center text-muted-foreground mb-7 break-all">
                {verify ? email : "首次验证邮箱后自动注册"}
              </p>
              {verify ? (
                <div className="grid justify-items-center gap-4">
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
                      autoComplete="email"
                      placeholder="name@example.com"
                      value={email}
                      disabled={busy}
                      onChange={(e) => mail(e.target.value)}
                    />
                  </div>
                </label>
              )}
            </motion.div>
          </AnimatePresence>
          <div ref={challenge} hidden={verify} className="mt-4 min-h-16" />
          {error && (
            <div role="alert" className="text-destructive mt-3">
              {error}
            </div>
          )}
          <Button
            type="submit"
            className="mt-5 w-full h-11 rounded-xl"
            disabled={
              busy || (verify ? code.length !== 6 : !token || !email.trim())
            }
          >
            {busy ? <LoaderCircle className="animate-spin" /> : null}
            {verify ? "登录" : "发送验证码"}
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
        </motion.form>
      </div>
    </main>
  );
}
