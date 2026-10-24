/** Read-only headless access probes; a loaded page is NOT a verified live quote. */
import { chromium } from "@playwright/test";

const targets = [
  [
    "skyscanner",
    "https://www.skyscanner.com/transport/flights/pit/lax/261113/261115/?adults=1&cabinclass=economy&rtn=1",
  ],
  [
    "kayak-hotels",
    "https://www.kayak.com/hotels/Los-Angeles,CA-c16078/2026-11-13/2026-11-15/1adults",
  ],
  [
    "kayak-cars",
    "https://www.kayak.com/cars/LAX-a3072/2026-11-13-12h/2026-11-15-12h?sort=price_a",
  ],
  [
    "airbnb",
    "https://www.airbnb.com/s/Los-Angeles--CA/homes?checkin=2026-11-13&checkout=2026-11-15&adults=1",
  ],
  [
    "ctrip-hotels",
    "https://hotels.ctrip.com/hotels/list?city=2&checkin=2026/11/13&checkout=2026/11/15&adult=1",
  ],
  ["ehi", "https://www.1hai.cn/"],
  ["shenzhou", "https://www.zuche.com/"],
];

const browser = await chromium.launch({ headless: true });
try {
  const results = await Promise.all(
    targets.map(async ([provider, url]) => {
      const context = await browser.newContext({ locale: "en-US" });
      const page = await context.newPage();
      try {
        const response = await page.goto(url, {
          waitUntil: "domcontentloaded",
          timeout: 20000,
        });
        // Observe a bounded settled DOM; never solve/bypass a challenge or use user cookies.
        await page.locator("body").waitFor({ state: "visible", timeout: 5000 });
        const body = (
          await page.locator("body").innerText({ timeout: 5000 })
        ).slice(0, 16000);
        const blocker =
          /captcha|verify you are human|unusual traffic|access denied|are you a (person or a )?robot|what is a bot|安全验证|访问验证|滑块验证|人机验证/i.exec(
            body,
          )?.[0] ?? null;
        const title = await page.title();
        const accessState = blocker
          ? "bot_blocked"
          : /登录|login|sign in/i.test(title)
            ? "login_required"
            : provider === "airbnb" && /Search results/.test(body)
              ? "public_listings_loaded"
              : "page_loaded_not_quote_verified";
        return {
          provider,
          requestedUrl: url,
          finalUrl: page.url(),
          status: response?.status(),
          title,
          accessState,
          blocker,
          text: body.slice(0, 6000),
          liveQuoteVerified: false,
        };
      } catch (error) {
        return {
          provider,
          requestedUrl: url,
          error: error.name,
          detail: String(error.message).split("\n")[0],
          liveQuoteVerified: false,
        };
      } finally {
        await context.close();
      }
    }),
  );
  process.stdout.write(
    JSON.stringify(
      {
        scope:
          "Synthetic dated public-access probes; no login, booking, payment or CAPTCHA bypass; page text is not a normalized quote",
        results,
      },
      null,
      2,
    ),
  );
} finally {
  await browser.close();
}
