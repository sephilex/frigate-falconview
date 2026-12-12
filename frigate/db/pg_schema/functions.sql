-- SQLite function shims used by Frigate queries on PostgreSQL.
--
-- These cover the SQLite functions Frigate calls directly, either through
-- peewee fn.* calls or raw SQL fragments. Every function is CREATE OR
-- REPLACE, so this file is applied on every startup.
--
-- Functions that call another function from this file pin their search_path
-- to the one in effect when they were created. pg_dump and pg_restore run
-- with an empty search_path, so an unqualified call to a helper would fail
-- when a restore evaluates one of these functions.
--
-- PL/pgSQL functions with an EXCEPTION block start a subtransaction on every
-- call. PostgreSQL forbids starting a subtransaction anywhere in parallel
-- mode ("cannot start subtransactions during a parallel operation"), and
-- the leader stays in parallel mode for the whole query once a plan has a
-- Gather node, so PARALLEL RESTRICTED is not enough: the leader fails while
-- evaluating the function above the Gather. These functions are PARALLEL
-- UNSAFE, which keeps any query that calls them out of parallel mode. The SQL
-- wrappers that call them are PARALLEL UNSAFE too, since SET search_path
-- keeps them from being inlined and the planner only sees their own label.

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
LANGUAGE sql IMMUTABLE PARALLEL SAFE
SET search_path FROM CURRENT AS $fn$
    SELECT doc #>> frigate_json_path(path);
$fn$;

CREATE OR REPLACE FUNCTION json_extract(doc json, path text)
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE
SET search_path FROM CURRENT AS $fn$
    SELECT doc::jsonb #>> frigate_json_path(path);
$fn$;

-- applies SQLite date modifiers such as '-5 hour' and '30 minute' to a UTC
-- timestamp, returning NULL for modifiers that cannot be applied
CREATE OR REPLACE FUNCTION frigate_apply_modifiers(ts timestamp, modifiers text[])
RETURNS timestamp
LANGUAGE plpgsql IMMUTABLE PARALLEL UNSAFE AS $fn$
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
LANGUAGE plpgsql IMMUTABLE PARALLEL UNSAFE AS $fn$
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
LANGUAGE sql IMMUTABLE PARALLEL UNSAFE
SET search_path FROM CURRENT AS $fn$
    SELECT to_char(
        frigate_apply_modifiers(to_timestamp(value) AT TIME ZONE 'UTC', modifiers),
        'YYYY-MM-DD HH24:MI:SS'
    );
$fn$;

CREATE OR REPLACE FUNCTION datetime(value text, VARIADIC modifiers text[] DEFAULT '{}')
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL UNSAFE
SET search_path FROM CURRENT AS $fn$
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
LANGUAGE sql IMMUTABLE PARALLEL UNSAFE
SET search_path FROM CURRENT AS $fn$
    SELECT frigate_strftime(
        fmt,
        frigate_apply_modifiers(frigate_time_value(value, modifiers), modifiers)
    );
$fn$;

CREATE OR REPLACE FUNCTION strftime(fmt text, value double precision, VARIADIC modifiers text[] DEFAULT '{}')
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL UNSAFE
SET search_path FROM CURRENT AS $fn$
    SELECT frigate_strftime(
        fmt,
        frigate_apply_modifiers(to_timestamp(value) AT TIME ZONE 'UTC', modifiers)
    );
$fn$;

-- frigate_glob(value, pattern) matches like SQLite GLOB: case sensitive,
-- * and ? wildcards, and [...] character classes with ^ for negation.
-- frigate_glob_to_regex returns NULL for a pattern that can never match,
-- such as one with an unclosed [, which SQLite treats as matching nothing.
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
    k integer;
    negate boolean;
    class_out text;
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
            j := i + 1;
            negate := substr(pattern, j, 1) = '^';
            IF negate THEN
                j := j + 1;
            END IF;

            -- a ] right after [ or [^ is part of the class, as in SQLite
            IF substr(pattern, j, 1) = ']' THEN
                close_at := position(']' IN substr(pattern, j + 1));
                IF close_at > 0 THEN
                    close_at := close_at + 1;
                END IF;
            ELSE
                close_at := position(']' IN substr(pattern, j));
            END IF;

            IF close_at = 0 THEN
                RETURN NULL;
            END IF;

            -- every class member is copied as a literal, escaping the
            -- characters that are special inside a regex bracket expression,
            -- so [: [. and [= never start a POSIX class, collating element,
            -- or equivalence class, while - still forms a range
            class_out := CASE WHEN negate THEN '[^' ELSE '[' END;
            k := j;
            WHILE k < j + close_at - 1 LOOP
                c := substr(pattern, k, 1);
                IF c IN ('\', '[', ']', '^') THEN
                    class_out := class_out || '\' || c;
                ELSE
                    class_out := class_out || c;
                END IF;
                k := k + 1;
            END LOOP;

            out := out || class_out || ']';
            i := j + close_at;
            CONTINUE;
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

-- an invalid class, such as the reversed range [z-a], matches nothing like
-- on SQLite instead of failing the whole query
CREATE OR REPLACE FUNCTION frigate_glob(value text, pattern text)
RETURNS boolean
LANGUAGE plpgsql IMMUTABLE PARALLEL UNSAFE
SET search_path FROM CURRENT AS $fn$
DECLARE
    regex text;
BEGIN
    IF value IS NULL OR pattern IS NULL THEN
        RETURN NULL;
    END IF;

    regex := frigate_glob_to_regex(pattern);

    IF regex IS NULL THEN
        RETURN FALSE;
    END IF;

    RETURN value ~ regex;
EXCEPTION WHEN invalid_regular_expression THEN
    RETURN FALSE;
END;
$fn$;

-- frigate_regexp(value, pattern) is REGEXP with SQLite's semantics, where the
-- registered function treats an invalid pattern as no match instead of an
-- error that fails the whole query
CREATE OR REPLACE FUNCTION frigate_regexp(value text, pattern text)
RETURNS boolean
LANGUAGE plpgsql IMMUTABLE PARALLEL UNSAFE AS $fn$
BEGIN
    IF value IS NULL OR pattern IS NULL THEN
        RETURN FALSE;
    END IF;

    RETURN value ~ pattern;
EXCEPTION WHEN invalid_regular_expression THEN
    RETURN FALSE;
END;
$fn$;
