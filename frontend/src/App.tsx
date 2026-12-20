import { useState, useEffect } from "react";
import { Settings, type Tab } from "./components/settings/Settings";
import { useTheme } from "./lib/theme";
import { type Config, load, message } from "./lib/api";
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
      <button onClick={() => open("providers")}>设置</button>
      {tab && (
        <Settings
          {...mode}
          initial={tab}
          config={config}
          update={update}
          close={() => open(null)}
        />
      )}
    </>
  );
}
