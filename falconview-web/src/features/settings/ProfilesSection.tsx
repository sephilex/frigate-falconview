/**
 * Scene Modes / Profiles section (/settings/profiles):
 * Immediate activation/deactivation via PUT /api/camera/<wildcard>/set/profile,
 * empty-profiles handling (common on upstream setups), and creating or removing
 * scene modes under config.profiles.
 */
import { Check, Layers, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { apiClient } from "@/api/client";
import controls from "@/components/controls.module.css";
import { useToast } from "@/components/toastContext";
import { useActiveProfile, useProfiles } from "@/shell/adminData";
import { NO_PROFILE } from "@/shell/ProfileSelector";
import { EffectBadge } from "./EffectBadge";
import { useSettingsContext } from "./SettingsContext";
import styles from "./Settings.module.css";

export function ProfilesSection() {
  const { t } = useTranslation(["fv/settings"]);
  const { config, getValue, stagePatch } = useSettingsContext();
  const toast = useToast();
  const { data: profilesResp, mutate: mutateProfiles } = useProfiles();
  const { data: activeResp, mutate: mutateActive } = useActiveProfile();

  const [busySwitch, setBusySwitch] = useState(false);
  const [newName, setNewName] = useState("");
  const [newFriendly, setNewFriendly] = useState("");

  const activeName =
    activeResp?.active_profile ?? profilesResp?.active_profile ?? null;

  const definedProfiles =
    getValue<Record<string, { friendly_name?: string | null }>>(
      "profiles",
      {},
    ) ?? {};

  // Merge API-listed profiles + staged drafts in settings
  const allNames = Array.from(
    new Set([
      ...(profilesResp?.profiles ?? []).map((p) => p.name),
      ...Object.keys(definedProfiles),
    ]),
  );

  const switchProfile = async (name: string) => {
    if (busySwitch) return;
    setBusySwitch(true);
    try {
      await apiClient.put("camera/*/set/profile", { value: name });
      await Promise.all([mutateActive(), mutateProfiles()]);
      toast.success(t("profiles.switchedToast"));
    } catch {
      toast.error(t("profiles.switchFailed"));
    } finally {
      setBusySwitch(false);
    }
  };

  const countCameraOverrides = (profileName: string) => {
    return Object.values(config?.cameras ?? {}).filter(
      (cam) => cam?.profiles && profileName in cam.profiles,
    ).length;
  };

  const addProfile = () => {
    const slug = newName
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, "_");
    if (!slug) return;
    stagePatch(`profiles.${slug}`, {
      friendly_name: newFriendly.trim() || slug,
    });
    setNewName("");
    setNewFriendly("");
  };

  return (
    <div className={styles.fieldList}>
      <section className={styles.card}>
        <div className={styles.cardHeader}>
          <div className={styles.btnGroup}>
            <Layers size={18} strokeWidth={1.75} aria-hidden />
            <h2>{t("profiles.heading")}</h2>
          </div>
          <EffectBadge tier="immediate" />
        </div>

        <div className={styles.notice}>
          <div style={{ flex: 1 }}>
            <span className={styles.metaText}>{t("profiles.activeLabel")}</span>
            <div>
              <strong>
                {activeName
                  ? definedProfiles[activeName]?.friendly_name || activeName
                  : t("profiles.noneActive")}
              </strong>
            </div>
          </div>
          {activeName ? (
            <button
              type="button"
              className={controls.button}
              disabled={busySwitch}
              onClick={() => void switchProfile(NO_PROFILE)}
            >
              {t("profiles.deactivateBtn")}
            </button>
          ) : null}
        </div>

        {allNames.length === 0 ? (
          <p className={styles.metaText} data-testid="profiles-empty">
            {t("profiles.empty")}
          </p>
        ) : (
          <div className={styles.fieldList}>
            {allNames.map((name) => {
              const apiEntry = profilesResp?.profiles?.find(
                (p) => p.name === name,
              );
              const friendly =
                definedProfiles[name]?.friendly_name ||
                apiEntry?.friendly_name ||
                name;
              const isActive = activeName === name;
              const overrideCount = countCameraOverrides(name);

              return (
                <div key={name} className={styles.notice}>
                  <div style={{ flex: 1 }}>
                    <strong>{friendly}</strong>{" "}
                    <span className={`${styles.metaText} mono`}>{name}</span>
                    <div className={styles.metaText}>
                      {t("profiles.camerasUsing", { count: overrideCount })}
                    </div>
                  </div>
                  <div className={styles.btnGroup}>
                    <button
                      type="button"
                      className={
                        isActive
                          ? controls.button
                          : `${controls.button} ${controls.primary}`
                      }
                      disabled={busySwitch || isActive}
                      onClick={() => void switchProfile(name)}
                    >
                      {isActive ? (
                        <Check size={14} strokeWidth={1.75} aria-hidden />
                      ) : null}
                      {t("profiles.activateBtn")}
                    </button>
                    <button
                      type="button"
                      className={controls.button}
                      aria-label={`${t("profiles.deleteBtn")} ${name}`}
                      onClick={() => stagePatch(`profiles.${name}`, null)}
                    >
                      <Trash2 size={14} strokeWidth={1.75} aria-hidden />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      <section className={styles.card}>
        <h3>{t("profiles.createBtn")}</h3>
        <div className={styles.inlineGrid}>
          <label className={styles.fieldControlWrap}>
            <span className={styles.fieldLabel}>
              {t("profiles.createLabel")}
            </span>
            <input
              type="text"
              className={styles.input}
              placeholder={t("profiles.createNamePlaceholder")}
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
            />
          </label>
          <label className={styles.fieldControlWrap}>
            <span className={styles.fieldLabel}>
              {t("profiles.createFriendly")}
            </span>
            <input
              type="text"
              className={styles.input}
              placeholder={t("profiles.createFriendlyPlaceholder")}
              value={newFriendly}
              onChange={(e) => setNewFriendly(e.target.value)}
            />
          </label>
        </div>
        <div>
          <button
            type="button"
            className={controls.button}
            disabled={!newName.trim()}
            onClick={addProfile}
          >
            <Plus size={14} strokeWidth={1.75} aria-hidden />
            {t("profiles.createBtn")}
          </button>
        </div>
      </section>
    </div>
  );
}
