import React from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./style.css";
import "./simplify.css";
import "./viralSearch.css";
import "./workspaceTheme.css";
createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
if ("serviceWorker" in navigator && import.meta.env?.PROD)
  navigator.serviceWorker.register("/sw.js").catch(() => {});
