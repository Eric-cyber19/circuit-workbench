import { createRoot } from "react-dom/client";
import App from "./App";
import "./styles.css";

// No <StrictMode>: its double mount makes drei's <Html> drop the first in-scene label.
createRoot(document.getElementById("root")!).render(<App />);
