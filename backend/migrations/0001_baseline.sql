-- 0001 baseline: installation identity (used to prove persistence across db-down/db-up, DB-06).
CREATE TABLE app.installation (
    id          uuid PRIMARY KEY,
    created_at  timestamptz NOT NULL DEFAULT now(),
    note        text NOT NULL DEFAULT ''
);
