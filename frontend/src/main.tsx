import React from "react";
import ReactDOM from "react-dom/client";
import "./index.css";
import App from "./App";

try {
  const savedTheme = localStorage.getItem("smady-theme");
  document.documentElement.dataset.theme = savedTheme === "dark" ? "dark" : "light";
} catch {
  document.documentElement.dataset.theme = "light";
}

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
