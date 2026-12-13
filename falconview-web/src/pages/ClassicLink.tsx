/** Opens the same content in the classic UI while a page is not built yet. */
import { Undo2 } from "lucide-react";
import { useLocation } from "react-router-dom";
import { useTranslation } from "react-i18next";
import controls from "@/components/controls.module.css";
import { classicPathFor } from "@/routing/deepLinks";
import { switchToClassic } from "@/shell/classicUi";

export function ClassicLink({ primary = false }: { primary?: boolean }) {
  const { t } = useTranslation();
  const location = useLocation();
  const target = classicPathFor(location.pathname, location.search);
  return (
    <button
      type="button"
      className={
        primary ? `${controls.button} ${controls.primary}` : controls.button
      }
      onClick={() => switchToClassic(target)}
    >
      <Undo2 size={16} strokeWidth={1.75} aria-hidden />
      {t("actions.openInClassic")}
    </button>
  );
}
