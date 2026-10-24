/**
 * UI string catalog. One flat key space per locale; the `zh` table defines the
 * canonical key set and English falls back to it when a key is missing.
 *
 * Count-sensitive strings use `<base>_one` / `<base>_other` suffixes and are
 * resolved through Intl.PluralRules (see `translateCount`). Chinese has no
 * plural forms, so it only needs `_other`.
 *
 * `{name}` placeholders are interpolated by `translate`.
 */

import { bcp47, type Locale } from "./locale";

const zh = {
  "app.title": "旅行规划",

  // Loading / empty / error states
  "state.loading": "加载中…",
  "state.loadingMap": "地图加载中…",
  "state.backendUnreachable": "连不上后端服务",
  "state.startItWith": "启动命令：",
  "state.noActiveTrip": "当前没有激活的行程。运行",
  "state.googleKeyMissing": "未设置 Google 地图 key。",
  "state.amapKeyMissing": "未设置高德地图 key。",
  "state.mapKeyHint":
    "把 key 填进 .env 后重启服务即可启用；没有地图也能查看行程列表。",

  // Live plan updates
  "live.live": "实时同步",
  "live.connecting": "连接中…",
  "live.polling": "定时同步",
  "live.offline": "已断开，重试中",
  "live.updated": "已更新 {time}",
  "live.tooltip": "后端行程一改动就会自动刷新到这里，不用手动刷新页面。",

  // Controls
  "control.language": "语言",
  "export.pdf": "导出中文 PDF",
  "export.hint": "下载已生成的中文行程指南；在新标签页下载或预览 PDF",
  "export.preparing": "PDF 准备中",
  "export.missing": "PDF 未就绪",
  "export.failed": "PDF 准备失败",
  "export.unavailable": "PDF 状态不可用",
  "control.mapProvider": "地图",
  "control.theme": "主题",
  "theme.light": "浅色",
  "theme.system": "跟随系统",
  "theme.dark": "深色",

  // Day card
  "day.noItems": "今天还没有安排 —— 让 agent 加点吧。",
  "lodging.tonight": "今晚住",
  "bookings.title": "预订清单",
  "options.compared": "对比了 {n} 个选项（点开看全部）",
  "options.showAll": "显示全部 {n} 个",
  "options.showFewer": "收起",
  "options.fullScreen": "全屏查看",
  "options.close": "关闭",
  "options.sortBy": "按{column}排序",
  "options.yes": "是",
  "options.no": "否",
  "bookings.toBook": "待订 {n} 项",
  "bookings.estimated": "估计 {amount}",
  "bookings.unknownTotal": "总价待核实",
  "bookings.partialTotal": "已知小计 {amount}，另 {n} 项待核实",
  "bookings.booked": "已订",
  "bookings.unbooked": "未订",
  "bookings.book": "去订",
  "bookings.note":
    "价格是查询时页面显示的总价，以结算页为准；停车等另付费用不在内。",

  // Transit mode labels
  "transit.walk": "步行",
  "transit.drive": "驾车",
  "transit.transit": "交通",
  "transit.taxi": "出租车",
  "transit.uber": "网约车",
  "transit.bus": "公交",
  "transit.subway": "地铁",
  "transit.train": "火车",
  "transit.ferry": "轮渡",
  "transit.shuttle": "班车",
  "transit.flight": "航班",

  // Transit tooltips (day totals)
  "tt.driving": "驾车 / 汽车通行",
  "tt.ferry": "轮渡 / 船",
  "tt.walking": "步行",
  "tt.otherTransit": "公交 / 火车 / 其他",
  "tt.flightLongest": "当天最长航班（并行航班不累加）",

  // Flight row
  "flight.number": "航班号",
  "flight.depart": "出发",
  "flight.arrive": "到达",

  // Item tags
  "tag.mustBook": "必订",
  "tag.anchor": "锚点",
  "tag.splurge": "奢华",

  // Actions
  "action.bookNow": "立即预订 →",
  "action.book": "预订 →",

  // Street View / photo panel
  "sv.photo": "照片",
  "sv.streetViewTab": "Google 街景 ↗",
  "sv.close": "关闭面板",
  "sv.placePhoto": "地点照片",
  "sv.streetPreview": "街景预览",
  "sv.noPreview": "暂无预览",
  "sv.streetUnavailable": "街景不可用",
  "sv.openInteractive": "打开互动街景",
  "sv.googleStreetView": "Google 街景",
  "sv.googleMaps": "Google 地图",
  "sv.photoAlt": "{name} 的照片",
  "sv.streetAlt": "{name} 附近的街景",

  // Amap preview panel (domestic)
  "amap.panorama": "全景",
  "amap.domesticPreview": "国内预览",
  "amap.badgeBaidu": "百度全景",
  "amap.badgeAmap": "高德实拍",
  "amap.openBaiduPano": "打开百度全景",
  "amap.viewOnAmap": "在高德地图中查看",
  "amap.openPano": "打开全景",
  "amap.viewAmapShort": "在高德查看",
  "amap.noPreview": "无全景 / 照片",
  "amap.previewAlt": "{name} 的预览",

  // A11y / units (count-sensitive base keys use _one/_other)
  "a11y.stop": "第 {n} 站",
  "unit.perPerson": "/人",
  traveler_other: "{n}人",
  item_other: "{n}项",
} as const;

export type MessageKey = keyof typeof zh;

const en: Record<MessageKey, string> & {
  traveler_one: string;
  item_one: string;
} = {
  "app.title": "Travel Planner",

  "state.loading": "Loading…",
  "state.loadingMap": "Loading map…",
  "state.backendUnreachable": "Backend not reachable",
  "state.startItWith": "Start it with",
  "state.noActiveTrip": "No active trip. Run",
  "state.googleKeyMissing": "Google Maps key not set.",
  "state.amapKeyMissing": "Amap (高德) key not set.",
  "state.mapKeyHint":
    "Add the key to .env and restart the server to enable it; the day-list view still works without a map.",

  "live.live": "Live",
  "live.connecting": "Connecting…",
  "live.polling": "Syncing",
  "live.offline": "Offline, retrying",
  "live.updated": "Updated {time}",
  "live.tooltip":
    "Backend plan changes appear here automatically; no need to reload the page.",

  "control.language": "Language",
  "export.pdf": "Export English PDF",
  "export.preparing": "Preparing PDF",
  "export.missing": "PDF not ready",
  "export.failed": "PDF preparation failed",
  "export.unavailable": "PDF status unavailable",
  "export.hint":
    "Download the prebuilt English guidebook; download or preview in a new tab",
  "control.mapProvider": "Map",
  "control.theme": "Theme",
  "theme.light": "Light",
  "theme.system": "System",
  "theme.dark": "Dark",

  "day.noItems": "No items yet — ask the agent to add some.",
  "lodging.tonight": "Tonight",
  "bookings.title": "Bookings",
  "options.compared": "{n} options compared (open to see all)",
  "options.showAll": "Show all {n}",
  "options.showFewer": "Show fewer",
  "options.fullScreen": "Full screen",
  "options.close": "Close",
  "options.sortBy": "Sort by {column}",
  "options.yes": "Yes",
  "options.no": "No",
  "bookings.toBook": "{n} to book",
  "bookings.estimated": "est. {amount}",
  "bookings.unknownTotal": "Total unverified",
  "bookings.partialTotal": "Known subtotal {amount}; {n} unverified",
  "bookings.booked": "Booked",
  "bookings.unbooked": "Not booked",
  "bookings.book": "Book",
  "bookings.note":
    "Prices are the totals shown when checked; checkout decides. Parking and other extras are not included.",

  "transit.walk": "Walk",
  "transit.drive": "Drive",
  "transit.transit": "Transit",
  "transit.taxi": "Taxi",
  "transit.uber": "Rideshare",
  "transit.bus": "Bus",
  "transit.subway": "Subway",
  "transit.train": "Train",
  "transit.ferry": "Ferry",
  "transit.shuttle": "Shuttle",
  "transit.flight": "Flight",

  "tt.driving": "Driving / car transit",
  "tt.ferry": "Ferry / boat",
  "tt.walking": "Walking",
  "tt.otherTransit": "Bus / train / other transit",
  "tt.flightLongest":
    "Longest flight on this day (parallel flights are not summed)",

  "flight.number": "Flight number",
  "flight.depart": "Depart",
  "flight.arrive": "Arrive",

  "tag.mustBook": "must-book",
  "tag.anchor": "anchor",
  "tag.splurge": "splurge",

  "action.bookNow": "Book Now →",
  "action.book": "book →",

  "sv.photo": "Photo",
  "sv.streetViewTab": "Google Street View ↗",
  "sv.close": "Close panel",
  "sv.placePhoto": "Place photo",
  "sv.streetPreview": "Street View preview",
  "sv.noPreview": "No preview available",
  "sv.streetUnavailable": "Street View unavailable",
  "sv.openInteractive": "Open interactive",
  "sv.googleStreetView": "Google Street View",
  "sv.googleMaps": "Google Maps",
  "sv.photoAlt": "Photo of {name}",
  "sv.streetAlt": "Street View near {name}",

  "amap.panorama": "Panorama",
  "amap.domesticPreview": "Preview",
  "amap.badgeBaidu": "Baidu Panorama",
  "amap.badgeAmap": "Amap Photo",
  "amap.openBaiduPano": "Open Baidu Panorama",
  "amap.viewOnAmap": "View on Amap",
  "amap.openPano": "Open panorama",
  "amap.viewAmapShort": "View on Amap",
  "amap.noPreview": "No preview",
  "amap.previewAlt": "Preview of {name}",

  "a11y.stop": "Stop {n}",
  "unit.perPerson": "/pp",
  traveler_one: "{n} person",
  traveler_other: "{n} people",
  item_one: "{n} item",
  item_other: "{n} items",
};

const catalogs: Record<Locale, Record<string, string>> = { zh, en };

function interpolate(
  template: string,
  params?: Record<string, string | number>,
): string {
  if (!params) return template;
  let out = template;
  for (const [key, value] of Object.entries(params)) {
    out = out.split(`{${key}}`).join(String(value));
  }
  return out;
}

/** Look up a key, falling back to English then to the raw key. */
export function translate(
  locale: Locale,
  key: MessageKey,
  params?: Record<string, string | number>,
): string {
  const table = catalogs[locale] ?? en;
  const template = table[key] ?? en[key] ?? key;
  return interpolate(template, params);
}

/**
 * Resolve a count-sensitive string. `base` (e.g. "item") is combined with the
 * CLDR plural category for `n` in the active locale ("item_one" / "item_other").
 * `{n}` is always available to the template.
 */
export function translateCount(
  locale: Locale,
  base: "traveler" | "item",
  n: number,
  params?: Record<string, string | number>,
): string {
  const table = catalogs[locale] ?? en;
  const category = new Intl.PluralRules(bcp47(locale)).select(n);
  const template =
    table[`${base}_${category}`] ??
    table[`${base}_other`] ??
    en[`${base}_other`] ??
    base;
  return interpolate(template, { n, ...params });
}
