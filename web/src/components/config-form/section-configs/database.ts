import type { SectionConfigOverrides } from "./types";

const database: SectionConfigOverrides = {
  base: {
    sectionDocs: "/configuration/advanced/system#database",
    // pool.hnsw_ef_search is left out because it is applied without a restart
    restartRequired: [
      "engine",
      "url",
      "path",
      "sqlite",
      "sqlite_import",
      "pool.max_connections",
      "pool.stale_timeout",
      "pool.statement_timeout_ms",
      "pool.maintenance_statement_timeout_ms",
    ],
    fieldOrder: ["path"],
    advancedFields: [],
    uiSchema: {
      path: {
        "ui:options": { size: "md" },
      },
    },
  },
};

export default database;
