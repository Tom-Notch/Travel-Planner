# Booking-source access and quote quality

## Scope

Preferred research sources: Skyscanner for international flights; KAYAK for hotels
and car rentals; Airbnb for homes; Ctrip for domestic China travel; eHi and Shenzhou
for domestic rentals. Research and compare, never purchase or book automatically.

Access to a homepage, a search link or an actor's metadata does not establish
access to live, comparable inventory. Record these separately from actual quote
acquisition. Never label an indicative price or sandbox fixture a live quote.

## Observed headless probes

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

## Implementation order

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
