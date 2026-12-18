/** Translates detected object labels using the "objects" i18n namespace. */
import { useCallback } from "react";
import { useTranslation } from "react-i18next";
import { OBJECTS_NAMESPACE } from "./index";

export function useObjectLabel() {
  const { t } = useTranslation(OBJECTS_NAMESPACE);
  return useCallback(
    (label: string | null | undefined): string => {
      if (!label) return "";
      return t(label, { ns: OBJECTS_NAMESPACE, defaultValue: label });
    },
    [t],
  );
}
