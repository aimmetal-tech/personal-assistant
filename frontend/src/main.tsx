/// <reference types="vite/client" />
import { createRoot } from "react-dom/client";
import { MotionConfig } from "motion/react";
import "./index.css";
import { lazy, Suspense } from "react";
const Page = lazy(() =>
  location.pathname === "/login"
    ? import("./components/auth/Login")
    : import("./App"),
);
createRoot(document.getElementById("root")!).render(
  <MotionConfig reducedMotion="user" transition={{ duration: 0.18 }}>
    <Suspense fallback={null}>
      <Page />
    </Suspense>
  </MotionConfig>,
);
