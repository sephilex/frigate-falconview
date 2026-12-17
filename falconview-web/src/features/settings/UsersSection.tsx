/**
 * Users, Custom Roles & Security section (/settings/users):
 *  - User accounts CRUD (GET/POST /api/users, PUT password/role, DELETE user)
 *  - Role camera permissions (config.auth.roles.* via config/auth hot reload)
 *  - Authentication, Proxy & TLS settings (restart-required clearly badged)
 */
import { KeyRound, Plus, Shield, Trash2 } from "lucide-react";
import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import useSWR from "swr";
import { apiClient } from "@/api/client";
import { useAuth } from "@/auth/useAuth";
import controls from "@/components/controls.module.css";
import { Dialog } from "@/components/Dialog";
import { useToast } from "@/components/toastContext";
import { MASKED_CREDENTIAL_PLACEHOLDER } from "./configOps";
import { EffectBadge, SectionEffectSummary } from "./EffectBadge";
import {
  ConfigNumberField,
  ConfigSwitchField,
  ConfigTextField,
} from "./FieldRow";
import { useSettingsContext } from "./SettingsContext";
import type { UserRecord } from "./types";
import styles from "./Settings.module.css";

export function UsersSection() {
  const { t } = useTranslation(["fv/settings", "fv/common"]);
  const pwFormId = useId();
  const { cameraLabel } = useAuth();
  const { config, getValue, stagePatch } = useSettingsContext();
  const toast = useToast();

  const { data: users, mutate: mutateUsers } = useSWR<UserRecord[]>("users", {
    revalidateOnFocus: false,
  });

  const rolesMap = getValue<Record<string, string[]>>("auth.roles", {}) ?? {};
  const roleNames = Array.from(
    new Set(["admin", "viewer", ...Object.keys(rolesMap)]),
  );
  const cameraNames = Object.keys(config?.cameras ?? {}).filter(
    (name) => !name.startsWith("_replay_"),
  );

  const [newUsername, setNewUsername] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [newUserRole, setNewUserRole] = useState("viewer");
  const [newRoleName, setNewRoleName] = useState("");

  const [pwTarget, setPwTarget] = useState<string | null>(null);
  const [pwValue, setPwValue] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const handleCreateUser = async () => {
    if (!newUsername.trim()) return;
    if (newPassword.length < 12) {
      toast.error(t("users.passwordTooShort"));
      return;
    }
    setBusy(true);
    try {
      await apiClient.post("users", {
        username: newUsername.trim(),
        password: newPassword,
        role: newUserRole,
      });
      setNewUsername("");
      setNewPassword("");
      await mutateUsers();
      toast.success(t("saveBar.savedImmediate"));
    } catch {
      toast.error(t("users.createFailed"));
    } finally {
      setBusy(false);
    }
  };

  const handleChangeRole = async (username: string, role: string) => {
    try {
      await apiClient.put(`users/${encodeURIComponent(username)}/role`, {
        role,
      });
      await mutateUsers();
      toast.success(t("saveBar.savedImmediate"));
    } catch {
      toast.error(t("users.roleFailed"));
    }
  };

  const handleSetPassword = async () => {
    if (!pwTarget) return;
    if (pwValue.length < 12) {
      toast.error(t("users.passwordTooShort"));
      return;
    }
    setBusy(true);
    try {
      await apiClient.put(`users/${encodeURIComponent(pwTarget)}/password`, {
        password: pwValue,
      });
      setPwTarget(null);
      setPwValue("");
      toast.success(t("saveBar.savedImmediate"));
    } catch {
      toast.error(t("users.passwordFailed"));
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteUser = async () => {
    if (!deleteTarget) return;
    setBusy(true);
    try {
      await apiClient.delete(`users/${encodeURIComponent(deleteTarget)}`);
      setDeleteTarget(null);
      await mutateUsers();
      toast.info(t("saveBar.savedImmediate"));
    } catch {
      toast.error(t("users.deleteFailed"));
    } finally {
      setBusy(false);
    }
  };

  const toggleRoleCamera = (role: string, camera: string) => {
    const current = rolesMap[role] ?? [];
    const next = current.includes(camera)
      ? current.filter((c) => c !== camera)
      : [...current, camera];
    stagePatch(`auth.roles.${role}`, next, {
      explicitTopic: "config/auth",
      explicitRequiresRestart: false,
    });
  };

  return (
    <div className={styles.fieldList}>
      <div className={styles.sectionLead}>
        <h2>{t("users.heading")}</h2>
        <SectionEffectSummary
          paths={["auth.enabled", "tls.enabled", "auth.roles.viewer"]}
        />
      </div>

      <section className={styles.card}>
        <div className={styles.cardHeader}>
          <h3>{t("users.usersHeading")}</h3>
          <EffectBadge tier="immediate" />
        </div>

        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>{t("users.username")}</th>
                <th>{t("users.role")}</th>
                <th>{t("common.actions")}</th>
              </tr>
            </thead>
            <tbody>
              {(users ?? []).map((u) => (
                <tr key={u.username}>
                  <td className="mono">
                    <strong>{u.username}</strong>
                  </td>
                  <td>
                    <select
                      className={`${controls.selectField} ${styles.selectFull}`}
                      disabled={u.username === "admin"}
                      aria-label={`${u.username} ${t("users.role")}`}
                      value={u.role}
                      onChange={(e) =>
                        void handleChangeRole(u.username, e.target.value)
                      }
                    >
                      {roleNames.map((role) => (
                        <option key={role} value={role}>
                          {role}
                        </option>
                      ))}
                    </select>
                  </td>
                  <td>
                    <div className={styles.btnGroup}>
                      <button
                        type="button"
                        className={controls.button}
                        onClick={() => {
                          setPwTarget(u.username);
                          setPwValue("");
                        }}
                      >
                        <KeyRound size={14} strokeWidth={1.75} aria-hidden />
                        {t("users.changePasswordBtn")}
                      </button>
                      {u.username !== "admin" ? (
                        <button
                          type="button"
                          className={controls.button}
                          onClick={() => setDeleteTarget(u.username)}
                        >
                          <Trash2 size={14} strokeWidth={1.75} aria-hidden />
                          {t("users.deleteUserBtn")}
                        </button>
                      ) : null}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <form
          className={styles.fieldList}
          autoComplete="off"
          onSubmit={(e) => {
            e.preventDefault();
            void handleCreateUser();
          }}
        >
          <div className={styles.inlineGrid}>
            <label className={styles.fieldControlWrap}>
              <span className={styles.fieldLabel}>{t("users.username")}</span>
              <input
                type="text"
                autoComplete="off"
                className={styles.input}
                value={newUsername}
                onChange={(e) => setNewUsername(e.target.value)}
              />
            </label>
            <label className={styles.fieldControlWrap}>
              <span className={styles.fieldLabel}>{t("users.password")}</span>
              <input
                type="password"
                autoComplete="new-password"
                className={styles.input}
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
              />
            </label>
            <label className={styles.fieldControlWrap}>
              <span className={styles.fieldLabel}>{t("users.role")}</span>
              <select
                className={`${controls.selectField} ${styles.selectFull}`}
                value={newUserRole}
                onChange={(e) => setNewUserRole(e.target.value)}
              >
                {roleNames.map((role) => (
                  <option key={role} value={role}>
                    {role}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <div>
            <button
              type="submit"
              className={`${controls.button} ${controls.primary}`}
              disabled={busy || !newUsername.trim()}
            >
              <Plus size={14} strokeWidth={1.75} aria-hidden />
              {t("users.createUserBtn")}
            </button>
          </div>
        </form>
      </section>

      <section className={styles.card}>
        <div className={styles.cardHeader}>
          <div className={styles.btnGroup}>
            <Shield size={16} strokeWidth={1.75} aria-hidden />
            <h3>{t("users.rolesHeading")}</h3>
            <EffectBadge path="auth.roles.custom" />
          </div>
          <div className={styles.btnGroup}>
            <input
              type="text"
              className={styles.input}
              placeholder={t("users.addRolePlaceholder")}
              value={newRoleName}
              onChange={(e) => setNewRoleName(e.target.value)}
              style={{ inlineSize: "160px" }}
            />
            <button
              type="button"
              className={controls.button}
              disabled={!newRoleName.trim()}
              onClick={() => {
                const name = newRoleName.trim();
                if (!name || rolesMap[name]) return;
                stagePatch(`auth.roles.${name}`, [], {
                  explicitTopic: "config/auth",
                  explicitRequiresRestart: false,
                });
                setNewRoleName("");
              }}
            >
              {t("users.addRoleBtn")}
            </button>
          </div>
        </div>

        {Object.entries(rolesMap).map(([role, allowed]) => (
          <div key={role} className={styles.card}>
            <div className={styles.cardHeader}>
              <strong className="mono">{role}</strong>
              {role !== "admin" && role !== "viewer" ? (
                <button
                  type="button"
                  className={controls.button}
                  onClick={() =>
                    stagePatch(`auth.roles.${role}`, null, {
                      explicitTopic: "config/auth",
                      explicitRequiresRestart: false,
                    })
                  }
                >
                  <Trash2 size={14} strokeWidth={1.75} aria-hidden />
                </button>
              ) : null}
            </div>
            <div className={styles.pillGrid}>
              {cameraNames.map((cam) => (
                <label key={cam} className={styles.checkLabel}>
                  <input
                    type="checkbox"
                    disabled={role === "admin"}
                    checked={
                      role === "admin" ||
                      (Array.isArray(allowed) && allowed.includes(cam))
                    }
                    onChange={() => toggleRoleCamera(role, cam)}
                  />
                  {cameraLabel(cam)}
                </label>
              ))}
            </div>
          </div>
        ))}
      </section>

      <section className={styles.card}>
        <h3>{t("users.securityHeading")}</h3>
        <ConfigSwitchField
          path="auth.enabled"
          label={t("users.fields.authEnabled")}
        />
        <ConfigTextField
          path="auth.failed_login_rate_limit"
          label={t("users.fields.rateLimit")}
          placeholder="5/minute"
        />
        <ConfigSwitchField
          path="auth.cookie_secure"
          label={t("users.fields.cookieSecure")}
        />
        <ConfigNumberField
          path="auth.session_length"
          label={t("users.fields.sessionLength")}
          fallback={86400}
        />
        <ConfigTextField
          path="proxy.default_role"
          label={t("users.fields.proxyDefaultRole")}
          placeholder="viewer"
        />
        <ConfigTextField
          path="proxy.header_map.role"
          label={t("users.fields.proxyHeaderMap")}
          placeholder="Remote-Role"
        />
        <ConfigTextField
          path="proxy.auth_secret"
          type="password"
          label={t("users.fields.proxyAuthSecret")}
          placeholder={MASKED_CREDENTIAL_PLACEHOLDER}
        />
        <ConfigSwitchField
          path="tls.enabled"
          label={t("users.fields.tlsEnabled")}
        />
      </section>

      <Dialog
        open={pwTarget !== null}
        onClose={() => setPwTarget(null)}
        size="confirm"
        title={`${t("users.changePasswordBtn")}: ${pwTarget ?? ""}`}
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              onClick={() => setPwTarget(null)}
            >
              {t("fv/common:actions.cancel")}
            </button>
            <button
              type="submit"
              form={pwFormId}
              className={`${controls.button} ${controls.primary}`}
              disabled={busy}
            >
              {t("users.changePasswordBtn")}
            </button>
          </>
        }
      >
        <form
          id={pwFormId}
          autoComplete="off"
          onSubmit={(e) => {
            e.preventDefault();
            void handleSetPassword();
          }}
        >
          <label className={styles.fieldControlWrap}>
            <span className={styles.fieldLabel}>{t("users.password")}</span>
            <input
              type="password"
              autoComplete="new-password"
              className={styles.input}
              value={pwValue}
              onChange={(e) => setPwValue(e.target.value)}
            />
          </label>
        </form>
      </Dialog>

      <Dialog
        open={deleteTarget !== null}
        onClose={() => setDeleteTarget(null)}
        size="confirm"
        title={t("users.deleteUserTitle", { username: deleteTarget ?? "" })}
        footer={
          <>
            <button
              type="button"
              className={controls.button}
              data-autofocus
              onClick={() => setDeleteTarget(null)}
            >
              {t("fv/common:actions.cancel")}
            </button>
            <button
              type="button"
              className={`${controls.button} ${controls.danger}`}
              disabled={busy}
              onClick={() => void handleDeleteUser()}
            >
              {t("users.deleteUserBtn")}
            </button>
          </>
        }
      >
        <p>{t("users.deleteUserBody")}</p>
      </Dialog>
    </div>
  );
}
