/**
 * Skeleton for review, search and exports. Deep link parameters (review id,
 * search event) are shown so a forwarded link visibly lands, and the classic
 * UI opens the same item meanwhile.
 */
import { Fragment } from "react";
import { useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { AREA_MILESTONES } from "@/shell/navigation";
import { ClassicLink } from "./ClassicLink";
import styles from "./pages.module.css";

type Area = "review" | "search" | "exports";

const PARAMS: Record<Area, readonly string[]> = {
  review: ["id"],
  search: ["event", "query"],
  exports: ["id"],
};

export default function ViewPlaceholder({ area }: { area: Area }) {
  const { t } = useTranslation();
  const [params] = useSearchParams();
  const shown = PARAMS[area].filter((name) => params.get(name));

  return (
    <div className={styles.page}>
      <section className={styles.card} data-area={area}>
        <h2>{t(`placeholder.${area}.title`)}</h2>
        <p className={styles.body}>
          {t("placeholder.comingIn", {
            page: t(`nav.items.${area}`),
            milestone: AREA_MILESTONES[area],
          })}
        </p>
        {shown.length > 0 ? (
          <dl className={styles.kv} data-testid="deep-link-params">
            {shown.map((name) => (
              <Fragment key={name}>
                <dt>{t(`placeholder.params.${name}`)}</dt>
                <dd className="mono">{params.get(name)}</dd>
              </Fragment>
            ))}
          </dl>
        ) : null}
        <ClassicLink primary={shown.length > 0} />
      </section>
    </div>
  );
}
