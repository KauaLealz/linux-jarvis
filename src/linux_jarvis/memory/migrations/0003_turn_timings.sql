-- How long each stage of a request took (plan 2669-2670, core request 6). JSON object:
-- wait, context, sources, model_switch, first_text, first_say, trips, total (seconds).
ALTER TABLE turns ADD COLUMN timings TEXT;
