/** Native <dialog> helpers with a fallback for engines without showModal. */

/** showModal where available, the open attribute otherwise (old engines). */
export function openDialogElement(dialog: HTMLDialogElement): void {
  if (dialog.open) return;
  if (typeof dialog.showModal === "function") {
    try {
      dialog.showModal();
      return;
    } catch {
      // not connected or already open non modally
    }
  }
  dialog.setAttribute("open", "");
}

export function closeDialogElement(dialog: HTMLDialogElement): void {
  if (typeof dialog.close === "function") {
    dialog.close();
  } else {
    dialog.removeAttribute("open");
  }
}
