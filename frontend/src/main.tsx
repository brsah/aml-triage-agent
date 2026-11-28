import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";

import { App } from "./App";
import { AuthProvider } from "./auth";
import "./theme.css";

const apiUrl = (import.meta.env.VITE_API_URL as string | undefined) ?? "http://localhost:8000";

createRoot(document.getElementById("root") as HTMLElement).render(
  <StrictMode>
    <AuthProvider baseUrl={apiUrl}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </AuthProvider>
  </StrictMode>,
);
