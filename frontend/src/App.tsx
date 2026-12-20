import { Plane } from "./components/Plane";
import { themes, useTheme } from "./lib/theme";
import { Button } from "./components/ui/button";
export default function App() {
  const { theme, setTheme } = useTheme();
  return (
    <main className="grid place-content-center min-h-dvh gap-4">
      <Plane />
      {(Object.keys(themes) as (keyof typeof themes)[]).map((t) => (
        <Button
          key={t}
          variant={t === theme ? "default" : "outline"}
          onClick={() => setTheme(t)}
        >
          {themes[t]}
        </Button>
      ))}
    </main>
  );
}
