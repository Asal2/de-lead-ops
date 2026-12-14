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

{#- Every calendar day of a 'YYYY-MM' month as a timestamp, one row each (use in a
    select list over a relation with one row per month). Shared by both marts so the
    weekday count comes from the calendar, never from activity (M2c code review #5). -#}
{% macro month_calendar_days(month_col) -%}
    unnest(range(
        cast({{ month_col }} || '-01' as timestamp),
        cast({{ month_col }} || '-01' as timestamp) + interval 1 month,
        interval 1 day
    ))
{%- endmacro %}
