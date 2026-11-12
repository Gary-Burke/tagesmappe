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

Use a **Domain** property, verified via DNS. It covers `tagesmappe.de` and
`www.tagesmappe.de`, http and https, and needs no code.

1. Open <https://search.google.com/search-console> and sign in with the
   Google account that should own the data.
2. Add a property, choose **Domain** and enter `tagesmappe.de`.
3. Google shows a TXT record. Add it at your domain's DNS provider, then
   click **Verify**. DNS changes can take a while to become visible. Keep the
   TXT record afterwards: if it is removed, the property is no longer
   verified.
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
3. If the import is not available, add `https://www.tagesmappe.de/`, choose
   DNS verification and add the record Bing shows at your DNS provider.
   Then submit the same sitemap.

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
  and sent to Google in the sitemap. For other pages, see section 5.

## 5. Sitemap dates and IndexNow

Every page in the sitemap has a `<lastmod>`: the date its content last
changed. Search engines use it to decide what to crawl again.

- **Guides:** the `modified` date in `pages/guides.py`.
- **All other pages:** `PAGE_MODIFIED` in `pages/sitemaps.py`. Change a
  page's date when you change its text, `<title>`, meta description or
  structured data. Not for layout or styling changes. A test fails if a
  page in the sitemap has no date.

**IndexNow** reports changed pages to Bing and the other participating
search engines right after a deployment, instead of waiting for their next
crawl. Google does not take part; it reads the sitemap. After every
deployment, `bin/pre_deploy.sh` runs `python manage.py indexnow_ping`,
which reports each page whose `<lastmod>` is newer than last time.

Setup (one-time):

1. Create a key, for example with
   `python -c "import secrets; print(secrets.token_hex(16))"`.
2. Add it as the environment variable `INDEXNOW_KEY` of the app on
   Railway (web service), then deploy.
3. Check that `https://www.tagesmappe.de/<key>.txt` shows the key.
4. The deployment log shows "Reported N page(s) to IndexNow." The first
   run reports every page, later runs only the changed ones.

Without `INDEXNOW_KEY` the command does nothing. If IndexNow cannot be
reached, the deployment still succeeds and the pages are reported on the
next deployment. To see what would be reported without sending anything:
`python manage.py indexnow_ping --dry-run`.
