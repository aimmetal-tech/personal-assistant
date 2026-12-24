import { Guide } from "./components/Guide";
import { Chat } from "./components/chat/Chat";
import { useCallback, useState, useEffect, lazy, Suspense } from "react";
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
  const setProfile = useCallback(
    (profile: Config["profile"]) => update((c) => c && { ...c, profile }),
    [],
  );
  const [error, fail] = useState("");
  const [tab, open] = useState<Tab | null>(null);
  useEffect(() => {
    load()
      .then((c) => {
        update(c);
        if (c.profile.completed && !c.profile.tested) open("LLM");
        else if (c.profile.completed && !c.profile.embeddingTested)
          open("EMBEDDING");
        else if (c.profile.completed && !c.profile.subscriptions)
          open("subscriptions");
      })
      .catch((e) => fail(message(e)));
  }, []);
  if (!config)
    return (
      <main className="grid place-content-center min-h-dvh">
        {error || "正在加载…"}
      </main>
    );
  if (!config.profile.completed)
    return <Guide config={config} update={update} {...mode} />;
  return (
    <>
      <Chat
        setProfile={setProfile}
        config={config}
        open={open}
        setTheme={mode.setTheme}
      />
      {tab && (
        <Suspense fallback={null}>
          <Settings
            {...mode}
            initial={tab}
            config={config}
            update={(next) => {
              update(next);
              if (!next.profile.completed) open(null);
            }}
            close={() => open(null)}
          />
        </Suspense>
      )}
    </>
  );
}
