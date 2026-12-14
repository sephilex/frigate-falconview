/** Initializes the shared i18next instance with the bundled dictionaries. */
import i18n from "i18next";
import { initReactI18next } from "react-i18next";
import enAlerts from "../../public/locales/en/fv/alerts.json";
import enCommon from "../../public/locales/en/fv/common.json";
import enEvents from "../../public/locales/en/fv/events.json";
import enLive from "../../public/locales/en/fv/live.json";
import enProbe from "../../public/locales/en/fv/probe.json";
import zhAlerts from "../../public/locales/zh-CN/fv/alerts.json";
import zhCommon from "../../public/locales/zh-CN/fv/common.json";
import zhEvents from "../../public/locales/zh-CN/fv/events.json";
import zhLive from "../../public/locales/zh-CN/fv/live.json";
import zhProbe from "../../public/locales/zh-CN/fv/probe.json";

export async function initTestI18n(lng = "en") {
  if (!i18n.isInitialized) {
    await i18n.use(initReactI18next).init({
      lng,
      fallbackLng: "en",
      ns: ["fv/common", "fv/probe", "fv/live", "fv/events", "fv/alerts"],
      defaultNS: "fv/common",
      nsSeparator: ":",
      interpolation: { escapeValue: false },
      resources: {
        en: {
          "fv/common": enCommon,
          "fv/probe": enProbe,
          "fv/live": enLive,
          "fv/events": enEvents,
          "fv/alerts": enAlerts,
        },
        "zh-CN": {
          "fv/common": zhCommon,
          "fv/probe": zhProbe,
          "fv/live": zhLive,
          "fv/events": zhEvents,
          "fv/alerts": zhAlerts,
        },
      },
      react: { useSuspense: false },
    });
  } else if (i18n.language !== lng) {
    await i18n.changeLanguage(lng);
  }
  return i18n;
}
