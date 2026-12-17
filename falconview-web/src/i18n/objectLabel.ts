/** Translates detected object labels using the "objects" i18n namespace. */
import { useCallback } from "react";
import { useTranslation } from "react-i18next";

export function useObjectLabel() {
  const { t } = useTranslation("objects");
  return useCallback(
    (label: string | null | undefined): string => {
      if (!label) return "";
      return t(label, { ns: "objects", defaultValue: label });
    },
    [t],
  );
}
