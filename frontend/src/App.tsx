import { Chat } from "./components/chat/Chat";
import { useState, useEffect, lazy, Suspense } from "react";
import { type Tab } from "./components/settings/Settings";
import { useTheme } from "./lib/theme";
import { type Config, load, message } from "./lib/api";
const Settings = lazy(() =>
  import("./components/settings/Settings").then((m) => ({
    default: m.Settings,
  })),
);
export default function App() {
  const mode = useTheme();
  const [config, update] = useState<Config>();
  const [error, fail] = useState("");
  const [tab, open] = useState<Tab | null>(null);
  useEffect(() => {
    load()
      .then(update)
      .catch((e) => fail(message(e)));
  }, []);
  if (!config)
    return (
      <main className="grid place-content-center min-h-dvh">
        {error || "正在加载…"}
      </main>
    );
  return (
    <>
      <Chat config={config} open={open} setTheme={mode.setTheme} />
      {tab && (
        <Suspense fallback={null}>
          <Settings
            {...mode}
            initial={tab}
            config={config}
            update={update}
            close={() => open(null)}
          />
        </Suspense>
      )}
    </>
  );
}
