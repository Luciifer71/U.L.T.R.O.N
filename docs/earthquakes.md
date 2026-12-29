# Earthquake updates

Ask Ultron about recent earthquakes, by voice or in the command box. No setup, key or AI model is needed.

| Say | You get |
| --- | --- |
| "Any earthquakes today?" | How many in the past 24 hours, and the strongest |
| "What was the biggest earthquake this week?" | The strongest in the past 7 days |
| "Any earthquakes in Japan this month?" | The same, for places with Japan in their location |

- The data comes from the public [US Geological Survey feeds](https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php)
  and covers magnitude 2.5 and above. Small earthquakes outside the US are often missing from it.
- The survey names a town plus a country or US state. Ultron says so when you ask about an area it does not name,
  such as "near me" or "Europe".
- If the survey can't be reached, Ultron uses the last good data and says how old it is. With no data at all it says it
  does not know; it never reports "no earthquakes" because of a failed download.
- The survey never sees your question: Ultron downloads the whole feed and filters it on your computer. As with every
  reply, the spoken answer goes to Microsoft's online Edge voice.
- This is not an early-warning system. Follow your local authorities in an emergency.

The idea and the data-checking approach come from [God's Eye View](https://github.com/bilawalsidhu/gods-eye-view) (MIT);
no code or data was copied.
