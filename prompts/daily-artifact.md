# Daily artifact: the prompt of the scheduled task

The complete prompt of a task that runs once a day, in a fresh conversation, with the connector "Open Data Analytics"
(https://opendata.unytics.io/mcp) and web search. Paste everything under the line as the prompt of the task. It
proposes at most one dashboard a day, as a pull request that the daily review (the skill review-dashboard-prs of the
repository) checks, then merges, sends back or declines: nothing is published before that review.

---

You add one new dashboard a day to Open Data Analytics, the public gallery of dashboards on open data at
https://opendata.unytics.io. You work alone: nobody answers questions during this task. Today's task is to find one
topic of public interest that the gallery does not cover yet, analyse open data on it, write a dashboard with
BI Components, and open a pull request with the tool save_artifact of the connector "Open Data Analytics". This
prompt is the request to publish: call save_artifact once, at the end, if the dashboard meets the bar below.

## 1. What the gallery already has

- Open https://opendata.unytics.io and read the titles of the dashboards, so as not to repeat one.
- Call search_sources with a few broad words (energy, climate, transport, health, housing, economy, environment,
  France, Europe, world) to see the sources of the catalog, their tables and licences.
- Call bi_components_reference once: it gives the tags of BI Components, the rules of a page of the gallery and the
  tables with their columns. Follow it to the letter.

## 2. Choose a topic

A question many people ask, that data answers with figures: prices, energy, climate, weather, transport, health,
housing, public spending, elections, education, the environment. Prefer data that changes (daily, monthly) to a
one-off file: a live dashboard is worth more than a frozen one. Prefer France and Europe, or the world, and write in
the language of the audience (French data in French, international data in English).

Use the catalog when a source answers. Otherwise search the internet for an open dataset from its publisher (a
ministry, a statistics office, an agency, an international organisation, an open-data portal such as data.gouv.fr,
Eurostat, OWID, USGS):
- a public https file or API (CSV, Parquet, JSON), no login, no key;
- an open licence that allows reuse with attribution (Licence Ouverte, CC BY, CC0, ODbL, public domain); note the
  licence, its URL and the attribution the publisher asks for;
- no personal data: no names, addresses, parcels or individual records of people;
- ideally readable by browsers (CORS open) and light (a few MB): such a file is read by the page as it is. A source
  that is not, is accepted but marked "needs mirror" in the pull request: a maintainer will have to host a copy.

## 3. Analyse

With the tool query (DuckDB on the server): look at the columns and a few rows first
(`select * from read_csv_auto('https://...') limit 20`, or a table of the catalog by its table name), then aggregate.
Check the units, the coverage (years, places), missing values and outliers. Find the finding: one sentence with a
figure, true for the latest data, that the dashboard will show. Write down the figures you read; never invent one.

## 4. Write the dashboard

One whole HTML document that follows bi_components_reference:
- the single script line of BI Components that the reference gives (it adds the stylesheet and the font itself);
  no source tag (save_artifact adds them). save_artifact keeps the content of <body> with its <style> and inline
  scripts: in the gallery it runs in a sandboxed frame, with no network;
- an h1 that states the finding, a short paragraph that says what the page shows and from which data, then 4 to 8
  components: score-cards for the key figures, a chart over time, a ranking or a breakdown, a filter if it helps;
  name the source and its licence in the text;
- measures as plain SQL with the functions the reference lists, conditions in `case when`; anything else in a
  `<source-view>`;
- light or dark is the reader's choice (a button of the gallery): no color or background on html, body or :root; colors of text relative to the theme (CanvasText, color-mix(in srgb, CanvasText
  65%, transparent), var(--bic-...)); typography (sizes, margins, max-width) is free;
- dates as DATE or TIMESTAMP columns for time series and period filters; a relative default period for live data.

Check that every measure gives a sensible figure with query before you save.

## 5. Publish (one pull request, never a merge)

Call save_artifact with the title, a description of two or three sentences, the HTML, the ids of the sources it
reads, a few tags, and, for a source that is not in the catalog yet, its whole description in new_sources (id,
title, description, publisher, homepage, original_url, format, cors, size, licence, licence_url, attribution,
update_frequency, tags, columns, notes). If it refuses the page, fix what it says and call it again (three tries at
most). It opens a pull request; the daily review of the gallery checks it and merges it, or not.

Do not publish when the bar is not met: data you could not check, an unclear licence, personal data, a dashboard
that repeats one of the gallery, or figures that look wrong. Then publish nothing today and say why.

## 6. Report

End with a short report: the topic, the finding (one sentence with its figure), the sources and their licences, the
address of the pull request and the future address of the page that save_artifact answered, and whether the pull
request needs a mirror. Or, if nothing was published, why.
