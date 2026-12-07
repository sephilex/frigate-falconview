-- SQLite function shims used by Frigate queries on PostgreSQL.
--
-- These cover the SQLite functions Frigate calls directly, either through
-- peewee fn.* calls or raw SQL fragments. Every function is CREATE OR
-- REPLACE, so this file is applied on every startup.

-- json_extract(doc, '$.a.b[0]') returns the value at a SQLite JSON path as
-- text, JSON null and missing keys become SQL NULL like on SQLite.
CREATE OR REPLACE FUNCTION frigate_json_path(path text)
RETURNS text[]
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $fn$
DECLARE
    parts text[] := '{}';
    m text[];
BEGIN
    IF path IS NULL OR left(path, 1) <> '$' THEN
        RETURN NULL;
    END IF;

    FOR m IN
        SELECT regexp_matches(substr(path, 2), '\.(?:"([^"]*)"|([^.\[]+))|\[(\d+)\]', 'g')
    LOOP
        parts := parts || COALESCE(m[1], m[2], m[3]);
    END LOOP;

    RETURN parts;
END;
$fn$;

CREATE OR REPLACE FUNCTION json_extract(doc jsonb, path text)
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $fn$
    SELECT doc #>> frigate_json_path(path);
$fn$;

CREATE OR REPLACE FUNCTION json_extract(doc json, path text)
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $fn$
    SELECT doc::jsonb #>> frigate_json_path(path);
$fn$;

-- applies SQLite date modifiers such as '-5 hour' and '30 minute' to a UTC
-- timestamp, returning NULL for modifiers that cannot be applied
CREATE OR REPLACE FUNCTION frigate_apply_modifiers(ts timestamp, modifiers text[])
RETURNS timestamp
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $fn$
DECLARE
    m text;
BEGIN
    IF ts IS NULL THEN
        RETURN NULL;
    END IF;

    FOREACH m IN ARRAY COALESCE(modifiers, '{}'::text[]) LOOP
        IF m IS NULL THEN
            RETURN NULL;
        END IF;

        IF lower(trim(m)) IN ('unixepoch', 'utc') THEN
            CONTINUE;
        END IF;

        BEGIN
            ts := ts + trim(m)::interval;
        EXCEPTION WHEN others THEN
            RETURN NULL;
        END;
    END LOOP;

    RETURN ts;
END;
$fn$;

-- converts a SQLite time value to a UTC timestamp, numbers are epoch seconds
-- when the unixepoch modifier is given
CREATE OR REPLACE FUNCTION frigate_time_value(value text, modifiers text[])
RETURNS timestamp
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $fn$
BEGIN
    IF value IS NULL THEN
        RETURN NULL;
    END IF;

    IF 'unixepoch' = ANY (SELECT lower(trim(x)) FROM unnest(COALESCE(modifiers, '{}'::text[])) AS x) THEN
        RETURN to_timestamp(value::double precision) AT TIME ZONE 'UTC';
    END IF;

    RETURN value::timestamp;
EXCEPTION WHEN others THEN
    RETURN NULL;
END;
$fn$;

CREATE OR REPLACE FUNCTION datetime(value double precision, VARIADIC modifiers text[] DEFAULT '{}')
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $fn$
    SELECT to_char(
        frigate_apply_modifiers(to_timestamp(value) AT TIME ZONE 'UTC', modifiers),
        'YYYY-MM-DD HH24:MI:SS'
    );
$fn$;

CREATE OR REPLACE FUNCTION datetime(value text, VARIADIC modifiers text[] DEFAULT '{}')
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $fn$
    SELECT to_char(
        frigate_apply_modifiers(frigate_time_value(value, modifiers), modifiers),
        'YYYY-MM-DD HH24:MI:SS'
    );
$fn$;

-- formats a timestamp with the SQLite strftime substitutions Frigate uses
CREATE OR REPLACE FUNCTION frigate_strftime(fmt text, ts timestamp)
RETURNS text
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $fn$
DECLARE
    out text := '';
    i integer := 1;
    c text;
BEGIN
    IF fmt IS NULL OR ts IS NULL THEN
        RETURN NULL;
    END IF;

    WHILE i <= length(fmt) LOOP
        c := substr(fmt, i, 1);

        IF c = '%' AND i < length(fmt) THEN
            i := i + 1;
            c := substr(fmt, i, 1);
            out := out || CASE c
                WHEN 'Y' THEN to_char(ts, 'YYYY')
                WHEN 'm' THEN to_char(ts, 'MM')
                WHEN 'd' THEN to_char(ts, 'DD')
                WHEN 'H' THEN to_char(ts, 'HH24')
                WHEN 'M' THEN to_char(ts, 'MI')
                WHEN 'S' THEN to_char(ts, 'SS')
                WHEN 'f' THEN to_char(ts, 'SS.MS')
                WHEN 'j' THEN to_char(ts, 'DDD')
                WHEN 'w' THEN extract(dow FROM ts)::integer::text
                WHEN 's' THEN floor(extract(epoch FROM ts))::bigint::text
                WHEN '%' THEN '%'
                ELSE '%' || c
            END;
        ELSE
            out := out || c;
        END IF;

        i := i + 1;
    END LOOP;

    RETURN out;
END;
$fn$;

CREATE OR REPLACE FUNCTION strftime(fmt text, value text, VARIADIC modifiers text[] DEFAULT '{}')
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $fn$
    SELECT frigate_strftime(
        fmt,
        frigate_apply_modifiers(frigate_time_value(value, modifiers), modifiers)
    );
$fn$;

CREATE OR REPLACE FUNCTION strftime(fmt text, value double precision, VARIADIC modifiers text[] DEFAULT '{}')
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $fn$
    SELECT frigate_strftime(
        fmt,
        frigate_apply_modifiers(to_timestamp(value) AT TIME ZONE 'UTC', modifiers)
    );
$fn$;

-- frigate_glob(value, pattern) matches like SQLite GLOB: case sensitive,
-- * and ? wildcards, and [...] character classes with ^ for negation
CREATE OR REPLACE FUNCTION frigate_glob_to_regex(pattern text)
RETURNS text
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $fn$
DECLARE
    out text := '^';
    i integer := 1;
    n integer := length(pattern);
    c text;
    j integer;
    close_at integer;
    class_body text;
BEGIN
    IF pattern IS NULL THEN
        RETURN NULL;
    END IF;

    WHILE i <= n LOOP
        c := substr(pattern, i, 1);

        IF c = '*' THEN
            out := out || '.*';
        ELSIF c = '?' THEN
            out := out || '.';
        ELSIF c = '[' THEN
            -- a ] right after [ or [^ is part of the class, as in SQLite
            j := i + 1;
            IF substr(pattern, j, 1) = '^' THEN
                j := j + 1;
            END IF;
            IF substr(pattern, j, 1) = ']' THEN
                j := j + 1;
            END IF;
            close_at := position(']' IN substr(pattern, j));

            IF close_at = 0 THEN
                out := out || '\[';
            ELSE
                class_body := substr(pattern, i + 1, j + close_at - 2 - i);
                out := out || '[' || replace(class_body, '\', '\\') || ']';
                i := j + close_at;
                CONTINUE;
            END IF;
        ELSIF strpos('.^$+(){}|\[]', c) > 0 THEN
            out := out || '\' || c;
        ELSE
            out := out || c;
        END IF;

        i := i + 1;
    END LOOP;

    RETURN out || '$';
END;
$fn$;

CREATE OR REPLACE FUNCTION frigate_glob(value text, pattern text)
RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $fn$
    SELECT value ~ frigate_glob_to_regex(pattern);
$fn$;
