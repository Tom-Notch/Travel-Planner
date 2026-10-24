# Booking-source access and quote quality

## Scope

Preferred research sources: Skyscanner for international flights; KAYAK for hotels
and car rentals; Airbnb for homes; Ctrip for domestic China travel; eHi and Shenzhou
for domestic rentals. Research and compare, never purchase or book automatically.

Access to a homepage, a search link or an actor's metadata does not establish
access to live, comparable inventory. Record these separately from actual quote
acquisition. Never label an indicative price or sandbox fixture a live quote.

## Implemented named-source research (October 24 follow-up)

`booking_search` is now an MCP tool using maintained Apify actors and, for
Shenzhou, the official anonymous mobile endpoint through the existing `httpx`
dependency; no custom browser scraper or new SDK is required.
It does not book, pay, upgrade an account, use the user's browser, or activate a
trip. Server-owned `--allow-network` is still required. Before a new actor run,
the adapter verifies a non-paying FREE account and existing free allowance.
It will not start on a paid account under this authorization. A run has a $0.25
event-charge ceiling, and only the platform's existing free allowance is used.
The ceiling does not include every possible platform-compute/storage charge;
the verified free-account limit, not an assertion of zero resource use, prevents
out-of-pocket spend. New paid-plan use requires a separate owner decision.

Actual synthetic dated searches (not a user's booking) ran for November 13–15,
2026, one adult, PIT → LAX flights, Los Angeles hotels, and LAX car rental:

| Source       | Tested actor                               | Actual result through the MCP tool                                                                               |
| ------------ | ------------------------------------------ | ---------------------------------------------------------------------------------------------------------------- |
| Skyscanner   | `memo23/skyscanner-scraper`                | 3 itineraries returned, listed amounts USD 203 / 219.21 / 254.90; requested route/date matched                   |
| KAYAK hotels | `stealth_mode/kayak-hotels-search-scraper` | 2 properties, 15 unlocked supplier-rate rows after excluding member/private/locked rates and a display/ad record |
| KAYAK cars   | `khadinakbar/kayak-car-rental-scraper`     | 3 rental candidates (Class Special Car, Nissan Sentra, Nissan Versa); exact timed URL preserved                  |

These are source-listed research candidates, **not checkout-verified comparable
quotes**. Flight output does not expose a seller/deep link, independently echo
the requested currency, or establish a multi-adult whole-party price basis;
multi-adult `price_total` therefore remains unknown. Hotel room/bed configurations,
checkout fees and cancellation deadlines need verification. Rental insurance,
mandatory charges, deposit and driver eligibility need verification. None of
these live rows was relabeled fully comparable. Fees/terms missing in the source
stay missing; they never become zero or false.

The initial car actor test accepted `pickupTime`/`returnTime` but generated a URL
without time fields. The adapter instead supplies a fully dated/timed `startUrls`
URL. A second actual run retained noon pickup/return in that URL. In this mode the
actor omits separate pickup/return date fields; context is checked against the
URL, not those absent fields. Untimed/mismatched results retain their listed
amount but do not receive a matching-request `price_total`.

The older `jupri/skyscanner-flight` actor rejected run creation with
`full-permission-actor-not-approved`; no broad account permission was granted.
The replacement actor runs with limited permissions. Search-store listings are
discovery only: one advertised alternative returned 404, and the KAYAK hotel's
FREE-tier per-result price differed from the promotional lower tier price.

### Use and integration

Call `booking_search` with a typed `BookingQuery`. Flights default to Skyscanner;
hotel/car queries default to KAYAK. An unsupported platform/kind pairing fails
explicitly, never substitutes Google. KAYAK queries require explicit source location
slugs such as `Los-Angeles,CA-c16078` or `LAX-a3072`. Rentals additionally require
pickup/return times and driver age; there is no silently assumed age.

A query starts at most one actor run across concurrent retries. A `pending`
response means call the same query again to resume. Terminal results are cached
for four hours with their original observation time, actor/build/run provenance.
`refresh=true` requests new terminal research but does not duplicate a pending
run. A start request with a lost acknowledgement is recorded as uncertain and
will not automatically create another metered run. Failed or empty extraction
means unavailable evidence, not proof that the source has no inventory.

The returned `metadata.options` and `metadata.option_columns` fit the existing
bookings comparison table and PDF exporter. Merge these into the **matching**
reservation with `plan_replace_draft` and its current revision, preserving other
fields, prior research and the chosen option. The table distinguishes platform,
seller, source-listed amount, row currency and missing verification. New rows
carry `comparable=false` until actual terms are verified and therefore do not
satisfy `min_options_per_booking` merely by carrying a number. Legacy manually
authored option rows retain their prior counting behavior.

The legacy `flights search`/`FlightSearchClient` also now defaults to Skyscanner;
`--platform google_flights` is an explicit alternative. The retired `skyscanner50`
requests are removed. Source and carrier exclusions are part of the cache key.
For incomplete/multi-adult pricing, prefer the structured MCP research result
instead of the legacy numeric-total-only interface.

### Legacy explicit Google Flights audit

The explicit Google/SerpAPI alternative previously multiplied an already
whole-party amount by the requested adult count. A bounded actual Free Plan
comparison (two existing-allowance queries) found the identical DL 3684 / DL 634
itinerary on November 13, 2026, PIT → LAX, at USD 260 for one adult and USD 519
for two adults. The two-adult response independently echoed `adults=2`, USD,
route, date and cabin. Its total is retained as **519**, not doubled to 1,038.
Per-person display divides the source total only after that normalization.

The legacy Google path now verifies echoed request context and rejects invalid
or nonfinite amounts. A separate cache contract prevents old multiplied results
from being replayed; historic cache records are not overwritten or deleted.
Google remains an explicitly selected alternative, not a Skyscanner fallback.
This validates the amount basis, not missing baggage, seller or final checkout
conditions. One-way research is supported by this legacy contract. Its old
round-trip path only returned outbound choices at a round-trip price; without
the documented return-selection step it is now reported explicitly unsupported,
not mislabeled a complete itinerary. Structured Skyscanner round-trip research
is unaffected; no automatic source substitution is made.

## Additional Airbnb / Trip.com acquisition

The same `booking_search` adapter now also accepts `kind=home` (Airbnb by default)
and `kind=hotel, platform=tripcom` (explicit international Trip.com source, one
room). Location is a city/search string for these sources, not a KAYAK URL slug.
They reuse the same network/free-allowance policy, run receipts, cache, provenance,
and existing comparison-table metadata; no second scraping framework is added.

Actual follow-up searches on October 24, 2026:

- `tri_angle/airbnb-scraper`: three dated Los Angeles listings for November 13–15,
  one adult. Two rows returned totals explicitly described as calculated estimates
  (USD 112 / 243); those retain listed amounts but **no** matching-request total.
  The third returned an explicit USD 2,441.45 total and tax breakdown. All still
  require privacy/bed, missing fee and cancellation verification; none is certified
  checkout-comparable. Dorm/room labels are preserved, never assumed entire homes.
- `zen-studio/ctrip-hotel-prices-scraper`: Shanghai, same dates, one adult, one room,
  CNY. Actual rate plans included room/bed details, a CNY 738 tax-inclusive stay
  total, breakfast, payment/deposit information and a hotel-local cancellation
  deadline. The real MCP request retrieved a rate row and reused it on repeat.
  Rate capacity (`guests`) is not mistaken for requested occupancy (`adults`).
  Original nightly prices are not multiplied to manufacture a stay total.

**Trip.com is not silently substituted for domestic Ctrip.** The actor returns
Trip.com hotel links plus optional domestic Ctrip reference links. Rates remain
attributed to `tripcom` and warn that domestic inventory parity is unverified.
An explicit unsupported `platform=ctrip` request fails instead of calling Trip.com.
Final checkout/inventory verification is still required even when detailed terms
and a tax-inclusive source amount are available.

### Shenzhou anonymous daily-rate acquisition

`kind=car, platform=shenzhou` uses the official mobile site's read-only
`/resource/carrctapi/order/chooseCar/v3` query through `m.zuche.com/api/gw.do`.
The correct form-encoded DTO was observed in a fresh isolated mobile-browser
search, then tested directly without cookies, tokens or login. An initial
incorrect DTO returned `BASE001`; that was a request-shape error, not a service
outage or proof of an authentication requirement. No partner API approval is
claimed. The Apify bearer-authenticated client is never reused for this host.

Require explicit `shenzhou_location` pickup/return city IDs and a **GCJ-02**
pickup search point (not unconverted WGS-84), CNY, driver age, and China-local
pickup/return clocks. The anonymous endpoint does not apply requested driver age
or certify exact final branch/time availability. These remain explicit unknowns.
Source city IDs/coordinates must be resolved before searching; names are not
silently mapped to guessed IDs. A different return-city ID is query context, not
evidence that a particular one-way product is bookable.

Actual Beijing Capital Airport T3 search, November 13–15, 2026, noon pickup/return:
five department groups were returned by the public source. The MCP adapter limits
returned candidates as requested and retains model/branch provenance. Examples
include CNY 163 **per day**, not a CNY 326 all-in rental quote. Comparison metadata
has a separate daily-price column. Insurance, mandatory fees, deposit and driver
eligibility stay unverified; `price_total` remains null and `comparable=false`.
The direct adapter shares the four-hour query cache and writer lock, requires
server-owned network access, but does not require an Apify token or use its credit.

### Remaining authenticated access

Domestic Ctrip and eHi **remain outside the implemented adapter**.
A fresh isolated headless eHi request to `/Booking/Step2` redirected to its
phone-number login flow. The owner explicitly skipped both logins for this merge
because they are away from the MacBook; no user
browser, cookies, verification code, registration or order was accessed/submitted.
Login-dependent sources require a separately arranged authorized session.
Both authenticated sources remain follow-up work, not a blocker for landing the
completed changes under the owner's updated instruction. This change does not
claim all booking platforms are solved.

## Original direct-headless probes (before the actor integration)

Read-only Playwright Chromium, fresh isolated contexts, no user cookies, no visible
window and no CAPTCHA bypass. Synthetic searches used November 13–15, 2026 with one
adult, not an actual user's trip. Observed October 24, 2026 from this machine:

| Source                          | Observed result                                                      | What this establishes                                                                                 |
| ------------------------------- | -------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| Skyscanner flight search        | HTTP 200, “Are you a person or a robot?”                             | Bot challenge, **not** usable results                                                                 |
| KAYAK hotel and car search      | HTTP 200, “What is a bot?”                                           | Bot block, **not** usable results                                                                     |
| Airbnb dated Los Angeles search | Rendered dates, one guest, listing name and a two-night listed total | Public listing discovery works; fees, room type, occupancy and final checkout price remain unverified |
| Ctrip hotel search              | Redirect to login, title 登录首页                                    | Authenticated search needs a supported session; no quote acquired                                     |
| eHi                             | Public homepage and city/navigation content                          | Homepage reachable; dated inventory not yet verified                                                  |
| Shenzhou                        | Public homepage, location/date controls and rental-fee FAQ           | Homepage reachable; dated inventory not yet verified                                                  |

The repeatable diagnostic is `web/scripts/probe-booking-access.mjs`. Its recorded
page text is evidence of access state, not normalized offer data.

## APIs and maintained alternatives

- **Skyscanner official API:** partner approval is required. The current
  [application criteria](https://www.partners.skyscanner.net/contact/travel-api)
  exclude individual noncommercial use and identify a 100k monthly-active-user
  minimum for website partners. It is not a self-service personal API solution.
  [Authentication](https://developers.skyscanner.net/docs/getting-started/authentication).
- **KAYAK official APIs:** [Flights, Hotels and Cars](https://affiliates.kayak.com/apis)
  are partner products. Free sandbox access uses test-style data; production live
  prices require approval. Sandbox is useful for adapter testing, not comparisons.
- **Airbnb:** the [official API program](https://www.airbnb.com/help/article/3418)
  primarily describes host/software integrations. It is not evidence that this
  personal planner can obtain a general consumer-search API key. Public headless
  results are the demonstrated first path; evaluate details before treating a
  listed total as a bookable, all-in offer.
- **Ctrip:** existing [opencli browser adapters](https://github.com/partme-ai/opencli/blob/main/docs/adapters/browser/ctrip.md)
  document cookie-dependent hotel/flight searches. This is a reuse candidate, not
  a tested integration here. An authorized session may still require one-time
  login/verification; do not assume copied cookies work headlessly indefinitely.
- **Shenzhou:** its [official developer platform](https://developer.zuche.com/)
  advertises H5 and API integration with business onboarding, testing and launch.
  No production credentials or partner approval have been demonstrated here.
- **Apify:** existing credentials successfully read actor metadata. Verified
  metadata endpoints include `jupri/skyscanner-flight`, `jupri/kayak-flights`,
  `tri_angle/airbnb-scraper`, `khadinakbar/kayak-car-rental-scraper`. The tested
  `khadinakbar/kayak-hotels-scraper` identifier returns 404. No actor was launched,
  and metadata/marketing does not prove current dated-search success. Select a
  maintained actor only after inspecting its input schema, limitations, recent
  run evidence and cost, then validating actual results against the source.

## Original implementation assessment (before the follow-up above)

1. Preserve named-source selection in a provider request; do not silently use a
   Google Flights backend when the user requested Skyscanner. Existing flights
   code is SerpAPI primary plus a third-party RapidAPI `skyscanner50` fallback;
   there are no corresponding first-class hotel/home/car adapters yet.
   A read-only live probe found the configured `skyscanner50` airport endpoint
   returns HTTP 404, while the existing SerpAPI account endpoint is accessible.
   Neither observation is a verified flight quote; the retired endpoint needs
   replacement rather than another blind retry.
2. Define one typed quote contract reused by API, actor and browser adapters.
   Store source/platform, seller, requested dates/occupancy, observed-at time,
   currency, price unit and all-in/unknown-fee status, cancellation terms and a
   specific offer URL. Preserve unknown values instead of converting them to zero.
3. Implement public headless acquisition where demonstrated, starting with Airbnb
   discovery; normalize and check detail pages rather than presenting search-card
   summaries as checkout-verified offers.
4. For blocked sources, first check existing authorized API subscriptions and
   maintained actor capabilities. Treat CAPTCHA, login and partner approval as
   explicit access states. A GUI/CUA agent is not an automatic remedy for an IP or
   session block. Never silently open or commandeer the user's browser.
5. Where a user-authorized login is genuinely needed, arrange one explicit login
   interaction and protect the resulting session. Then test headless reuse. Keep
   browse/compare separate from booking/payment even when logged in.

## Comparable means the same product and conditions

- Flights: whole-party versus per-passenger amount, round-trip versus one-way,
  baggage, cabin/fare family, separate tickets/self-transfer, taxes, seller and
  refund/change terms. Audit the existing SerpAPI passenger multiplier against
  actual upstream semantics before trusting party totals.
- Hotels/homes: all nights and guests, room/bed configuration, private versus shared
  space, cleaning/service/resort fees, taxes, deposits and cancellation deadline.
- Cars: actual pickup/dropoff times and branches, one-way fees, mileage/fuel policy,
  mandatory service/insurance charges, driver eligibility and deposit/payment
  requirements. “From per day” is not a comparable rental total.

An agent should populate the app's existing option tables with verified comparable
offers and explicit missing fields, not merely deliver links for the user to redo
the research. Source-access diagnostics are only the first step toward that goal.
