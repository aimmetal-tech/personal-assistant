import { Guide } from "./components/Guide";
import { Chat } from "./components/chat/Chat";
import { useCallback, useState, useEffect, lazy, Suspense } from "react";
import { type Tab } from "./components/settings/Settings";
import { useTheme } from "./lib/theme";
import { type Config, load, message } from "./api/client";
const Settings = lazy(() =>
  import("./components/settings/Settings").then((m) => ({
    default: m.Settings,
  })),
);
export default function App() {
  const mode = useTheme();
  const [config, update] = useState<Config>();
  const setProfile = useCallback(
    (profile: Config["profile"]) => update((c) => c && { ...c, profile }),
    [],
  );
  const [error, fail] = useState("");
  const [tab, setTab] = useState<Tab>("providers");
  const [visible, show] = useState(location.pathname === "/settings");
  const [visited, visit] = useState(visible);
  function open(next: Tab) {
    if (location.pathname !== "/settings")
      history.pushState(null, "", "/settings");
    setTab(next);
    visit(true);
    show(true);
  }
  function close() {
    if (location.pathname !== "/") history.pushState(null, "", "/");
    show(false);
  }
  useEffect(() => {
    const navigate = () => {
      const settings = location.pathname === "/settings";
      if (settings) visit(true);
      show(settings);
    };
    const restore = (event: PageTransitionEvent) => {
      if (event.persisted) location.reload();
    };
    addEventListener("pageshow", restore);
    addEventListener("popstate", navigate);
    load()
      .then((c) => {
        update(c);
        if (!c.profile.completed) {
          if (location.pathname === "/settings")
            setTab(c.profile.step === 7 ? "EMBEDDING" : "providers");
          return;
        }
        if (!c.profile.tested) open("LLM");
        else if (!c.profile.embeddingTested) open("EMBEDDING");
        else if (!c.profile.subscriptions) open("subscriptions");
      })
      .catch((e) => fail(message(e)));
    return () => {
      removeEventListener("popstate", navigate);
      removeEventListener("pageshow", restore);
    };
  }, []);
  if (!config)
    return (
      <main className="grid place-content-center min-h-dvh">
        {error || "正在加载…"}
      </main>
    );
  const guided = !config.profile.completed;
  return (
    <>
      <div hidden={visible}>
        {guided ? (
          <Guide config={config} update={update} open={open} />
        ) : (
          <Chat
            setProfile={setProfile}
            config={config}
            open={open}
            setTheme={mode.setTheme}
          />
        )}
      </div>
      {visited && (
        <Suspense fallback={null}>
          <Settings
            key={guided ? "guide" : "chat"}
            {...mode}
            initial={tab}
            go={setTab}
            visible={visible}
            guided={
              guided
                ? config.profile.step === 7
                  ? "EMBEDDING"
                  : "LLM"
                : undefined
            }
            config={config}
            update={update}
            close={close}
          />
        </Suspense>
      )}
    </>
  );
}
