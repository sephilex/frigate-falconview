// Scene mode (profile) selector, admin only. Switching applies immediately
// through PUT /api/camera/*/set/profile with {"value": name}.
import { Check, ChevronDown, Layers } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { apiClient } from "@/api/client";
import { useAuth } from "@/auth/useAuth";
import { Popover } from "@/components/Popover";
import { useToast } from "@/components/toastContext";
import { useActiveProfile, useProfiles } from "./adminData";
import styles from "./Topbar.module.css";

export const NO_PROFILE = "none";

export function ProfileSelector() {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const toast = useToast();
  const { data: profiles, mutate: mutateProfiles } = useProfiles();
  const { data: active, mutate: mutateActive } = useActiveProfile();
  const [busy, setBusy] = useState(false);

  if (!isAdmin || !profiles || profiles.profiles.length === 0) return null;

  const activeName = active?.active_profile ?? profiles.active_profile ?? null;
  const labelOf = (name: string) =>
    profiles.profiles.find((p) => p.name === name)?.friendly_name || name;
  const current = activeName ? labelOf(activeName) : t("profile.none");

  const choose = async (name: string, close: () => void) => {
    close();
    if (busy || (name === NO_PROFILE ? !activeName : name === activeName)) {
      return;
    }
    setBusy(true);
    try {
      await apiClient.put("camera/*/set/profile", { value: name });
    } catch {
      setBusy(false);
      toast.error(t("profile.failed"));
      return;
    }
    setBusy(false);
    await Promise.all([mutateActive(), mutateProfiles()]);
    toast.success(
      name === NO_PROFILE
        ? t("profile.cleared")
        : t("profile.switched", { name: labelOf(name) }),
    );
  };

  const options = [
    ...profiles.profiles.map((p) => ({
      value: p.name,
      label: p.friendly_name || p.name,
      checked: p.name === activeName,
    })),
    { value: NO_PROFILE, label: t("profile.none"), checked: !activeName },
  ];

  return (
    <Popover
      kind="menu"
      label={t("profile.label", { name: current })}
      panelLabel={t("profile.menu")}
      triggerClassName={styles.chip}
      trigger={
        <>
          <Layers size={16} strokeWidth={1.75} aria-hidden />
          <span className={styles.wideOnly}>{current}</span>
          <ChevronDown size={14} strokeWidth={1.75} aria-hidden />
        </>
      }
    >
      {(close) => (
        <>
          <p className={styles.menuHead}>{t("profile.menuHint")}</p>
          {options.map((option) => (
            <button
              key={option.value}
              type="button"
              role="menuitemradio"
              aria-checked={option.checked}
              className={styles.menuItem}
              aria-disabled={busy || undefined}
              onClick={() => void choose(option.value, close)}
            >
              <span className={styles.grow}>{option.label}</span>
              {option.checked ? (
                <Check size={16} strokeWidth={1.75} aria-hidden />
              ) : null}
            </button>
          ))}
        </>
      )}
    </Popover>
  );
}
