import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Root } from "./App";
import "./chat.css";
import "./page.css";

const el = document.getElementById("root");
if (el === null) throw new Error("missing #root");
createRoot(el).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
