/** Initializes the shared i18next instance with the bundled dictionaries. */
import i18n from "i18next";
import { initReactI18next } from "react-i18next";
import enAlerts from "../../public/locales/en/fv/alerts.json";
import enCommon from "../../public/locales/en/fv/common.json";
import enEvents from "../../public/locales/en/fv/events.json";
import enLive from "../../public/locales/en/fv/live.json";
import enProbe from "../../public/locales/en/fv/probe.json";
import enSettings from "../../public/locales/en/fv/settings.json";
import enSystem from "../../public/locales/en/fv/system.json";
import zhAlerts from "../../public/locales/zh-CN/fv/alerts.json";
import zhCommon from "../../public/locales/zh-CN/fv/common.json";
import zhEvents from "../../public/locales/zh-CN/fv/events.json";
import zhLive from "../../public/locales/zh-CN/fv/live.json";
import zhProbe from "../../public/locales/zh-CN/fv/probe.json";
import zhSettings from "../../public/locales/zh-CN/fv/settings.json";
import zhSystem from "../../public/locales/zh-CN/fv/system.json";

// Minimal subset of the classic UI's shared /locales/{lng}/objects.json.
// Kept inline so `falconview-web/` builds standalone inside Docker without
// copying the classic `web/` directory into the `fv-web-build` stage.
const enObjects = {
  person: "Person",
  bicycle: "Bicycle",
  car: "Car",
  motorcycle: "Motorcycle",
  bus: "Bus",
  bird: "Bird",
  cat: "Cat",
  dog: "Dog",
  package: "Package",
  license_plate: "License Plate",
  face: "Face",
};

const zhObjects = {
  person: "人",
  bicycle: "自行车",
  car: "汽车",
  motorcycle: "摩托车",
  bus: "公交车",
  bird: "鸟",
  cat: "猫",
  dog: "狗",
  package: "包裹",
  license_plate: "车牌",
  face: "人脸",
};

export async function initTestI18n(lng = "en") {
  if (!i18n.isInitialized) {
    await i18n.use(initReactI18next).init({
      lng,
      fallbackLng: "en",
      ns: [
        "fv/common",
        "fv/probe",
        "fv/live",
        "fv/events",
        "fv/alerts",
        "fv/system",
        "fv/settings",
        "objects",
      ],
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
          "fv/system": enSystem,
          "fv/settings": enSettings,
          objects: enObjects,
        },
        "zh-CN": {
          "fv/common": zhCommon,
          "fv/probe": zhProbe,
          "fv/live": zhLive,
          "fv/events": zhEvents,
          "fv/alerts": zhAlerts,
          "fv/system": zhSystem,
          "fv/settings": zhSettings,
          objects: zhObjects,
        },
      },
      react: { useSuspense: false },
    });
  } else if (i18n.language !== lng) {
    await i18n.changeLanguage(lng);
  }
  return i18n;
}
