import { createRoot } from "react-dom/client";
import App from "./App";
import "@fontsource-variable/manrope/index.css";
import "@fontsource-variable/jetbrains-mono/index.css";
import "./style.css";

createRoot(document.getElementById("root")!).render(<App />);
