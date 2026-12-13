/** Toast API context (DESIGN.md section 6.11). */
import { createContext, useContext } from "react";

export type ToastKind = "success" | "info" | "error";

export type ToastAction = {
  label: string;
  to?: string;
  onClick?: () => void;
};

export type ToastOptions = {
  action?: ToastAction;
};

export type ToastApi = {
  show: (kind: ToastKind, message: string, options?: ToastOptions) => void;
  success: (message: string, options?: ToastOptions) => void;
  info: (message: string, options?: ToastOptions) => void;
  /** errors stay until dismissed */
  error: (message: string, options?: ToastOptions) => void;
};

export const ToastContext = createContext<ToastApi | null>(null);

export function useToast(): ToastApi {
  const api = useContext(ToastContext);
  if (!api) throw new Error("useToast must be used within ToastProvider");
  return api;
}
