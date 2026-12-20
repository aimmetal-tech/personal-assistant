import { useEffect, useState } from "react";
export const themes = { light: "浅色", dark: "深色", system: "跟随系统" };
export type Theme = keyof typeof themes;
export function themeValue(value: string | null): Theme {
  return value === "light" || value === "dark" ? value : "system";
}
export function useTheme() {
  const [theme, choose] = useState(() =>
    themeValue(localStorage.getItem("kuakua-theme")),
  );
  useEffect(() => {
    const media = matchMedia("(prefers-color-scheme: dark)");
    function apply() {
      document.documentElement.classList.toggle(
        "dark",
        theme === "dark" || (theme === "system" && media.matches),
      );
    }
    apply();
    media.addEventListener("change", apply);
    return () => media.removeEventListener("change", apply);
  }, [theme]);
  return {
    theme,
    setTheme: (t: Theme) => {
      localStorage.setItem("kuakua-theme", t);
      choose(t);
    },
  };
}
