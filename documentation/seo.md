# SEO monitoring

How to see whether the SEO work pays off: set up Google Search Console and
Bing Webmaster Tools once, record a baseline, then compare once a month.

Search Console and Bing Webmaster Tools need no code on the site and set no
cookies, so the Datenschutzerklärung and the cookie table do not change.
A web analytics tool (visitor tracking) would need those legal texts updated
first and is not part of this setup.

The menu names below are as of October 2026 and may change.

---

## 1. Google Search Console (one-time)

**Recommended: a "Domain" property, verified via DNS.** It covers
`tagesmappe.de` and `www.tagesmappe.de`, http and https, and needs no code.

1. Open <https://search.google.com/search-console> and sign in with the
   Google account that should own the data.
2. Add a property, choose **Domain** and enter `tagesmappe.de`.
3. Google shows a TXT record. Add it at your domain's DNS provider, then
   click **Verify**. DNS changes can take a while to become visible.

**Alternative without DNS access: a "URL prefix" property with an HTML tag.**

1. Add a property, choose **URL prefix** and enter
   `https://www.tagesmappe.de/`.
2. Choose the **HTML tag** method. Google shows
   `<meta name="google-site-verification" content="XXXX">`.
3. Copy only the `content` value (`XXXX`) and set it as the environment
   variable `GOOGLE_SITE_VERIFICATION` on Scalingo. After the restart every
   page contains the tag. Then click **Verify**.

**Then, for either property:**

4. **Sitemaps:** submit `https://www.tagesmappe.de/sitemap.xml`.
5. **URL inspection** (optional): inspect the new pages and click
   "Request indexing". Google also finds them through the sitemap.
   - `https://www.tagesmappe.de/arbeitszeiterfassung/`
   - `https://www.tagesmappe.de/urlaubsverwaltung/`
   - `https://www.tagesmappe.de/ratgeber/` and the four guides below it
   - `https://www.tagesmappe.de/ueber-uns/`

## 2. Bing Webmaster Tools (one-time)

1. Open <https://www.bing.com/webmasters> and sign in.
2. Use the option to import your site from Google Search Console. This takes
   over the verified site and the sitemap.
3. Without the import: add `https://www.tagesmappe.de/`, choose the meta tag
   method and set the `content` value as `BING_SITE_VERIFICATION` on
   Scalingo.

## 3. Baseline

Search Console can take a few days to show data after you add the property.
Then record the starting values. Use the same period each time (Search
Console → Performance → last 28 days) so the numbers are comparable.

### Site totals

| Date | Clicks | Impressions | Avg. CTR | Avg. position | Indexed pages | Notes |
|------|--------|-------------|----------|---------------|---------------|-------|
|      |        |             |          |               |               | Baseline |

- **Indexed pages:** Search Console → Indexing → Pages.

### Keywords

Search Console → Performance → Queries. Filter by each keyword ("Queries
containing"). An empty row is fine: it means Google does not show the site
for that keyword yet.

| Keyword | Target page | Impressions | Clicks | Avg. position |
|---------|-------------|-------------|--------|---------------|
| Arbeitszeiterfassung | `/arbeitszeiterfassung/` | | | |
| Zeiterfassung | `/arbeitszeiterfassung/` | | | |
| Arbeitszeit erfassen | `/arbeitszeiterfassung/`, `/` | | | |
| Arbeitszeiten | `/arbeitszeiterfassung/`, `/ratgeber/arbeitszeit-pausen/` | | | |
| Urlaubsverwaltung | `/urlaubsverwaltung/` | | | |
| Urlaub verwalten | `/urlaubsverwaltung/`, `/` | | | |
| Urlaubsplanung | `/urlaubsverwaltung/` | | | |
| Urlaubstage | `/urlaubsverwaltung/`, `/ratgeber/urlaubsanspruch/` | | | |
| Abwesenheiten | `/urlaubsverwaltung/` | | | |

### Page speed

Run <https://pagespeed.web.dev/> for `https://www.tagesmappe.de/` and
`https://www.tagesmappe.de/arbeitszeiterfassung/` (mobile). Note the
performance score and, if shown, the field data (LCP, INP, CLS). Field data
only appears once enough real visitors have been measured.

| Date | Page | Performance (mobile) | LCP | INP | CLS |
|------|------|----------------------|-----|-----|-----|
|      | `/` | | | | |
|      | `/arbeitszeiterfassung/` | | | | |

### Structured data

Test the homepage and one guide with
<https://search.google.com/test/rich-results> and note any errors. Google
does not show FAQ rich results for this kind of site, so their absence is
expected.

## 4. Once a month

- **Performance:** add a row to the tables above and compare.
- **Indexing → Pages:** check for errors and pages marked "Discovered –
  currently not indexed" or "Crawled – currently not indexed".
- **Enhancements** (breadcrumbs, etc.): fix structured data errors.
- **Ratgeber:** check whether the law has changed, especially the planned
  reform of the Arbeitszeitgesetz. When you update a guide, change its
  `modified` date in `pages/guides.py`: it is shown as "Stand" on the page
  and sent to Google in the sitemap.
