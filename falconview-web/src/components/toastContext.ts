/** Toast API context (DESIGN.md section 6.11). */
import { createContext, useContext } from "react";

export type ToastKind = "success" | "info" | "error";

export type ToastApi = {
  show: (kind: ToastKind, message: string) => void;
  success: (message: string) => void;
  info: (message: string) => void;
  /** errors stay until dismissed */
  error: (message: string) => void;
};

export const ToastContext = createContext<ToastApi | null>(null);

export function useToast(): ToastApi {
  const api = useContext(ToastContext);
  if (!api) throw new Error("useToast must be used within ToastProvider");
  return api;
}
