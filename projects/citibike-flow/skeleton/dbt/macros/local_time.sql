{#-
  Naive NY local time -> UTC and DST flags (P13, P51).

  `ts AT TIME ZONE tz` reads a naive timestamp as local time in `tz` (ICU). In the
  fall-back hour a local time happens twice and ICU picks the later (standard-time)
  instant; in the spring gap a local time never happens and ICU shifts it forward.
  Both are detected by round-tripping, so no DST dates are hard-coded:
    gap:       local -> instant -> local does not return the same local time
    ambiguous: the instant one hour earlier reads as the same local time (ICU picked
               the later instant, so the earlier one is the other reading)
-#}
{% macro local_instant(col) -%}
    ({{ col }} AT TIME ZONE '{{ var("local_tz") }}')
{%- endmacro %}

{% macro to_utc(col) -%}
    ({{ local_instant(col) }} AT TIME ZONE 'UTC')
{%- endmacro %}

{% macro is_dst_gap(col) -%}
    coalesce(({{ local_instant(col) }} AT TIME ZONE '{{ var("local_tz") }}') <> {{ col }}, false)
{%- endmacro %}

{% macro is_dst_ambiguous(col) -%}
    coalesce(
        (({{ local_instant(col) }} - INTERVAL 1 HOUR) AT TIME ZONE '{{ var("local_tz") }}') = {{ col }},
        false
    )
{%- endmacro %}
