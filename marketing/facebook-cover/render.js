// Exports cover.html as PNG files (German and English), 1640 x 924 px.
// Needs Node.js and Playwright: npm install playwright && npx playwright install chromium
// Run from this folder: node render.js
const path = require('path');
const { chromium } = require('playwright');

(async () => {
    const browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 1640, height: 924 } });
    const file = 'file://' + path.join(__dirname, 'cover.html');

    for (const lang of ['de', 'en']) {
        await page.goto(lang === 'en' ? `${file}?lang=en` : file);
        await page.evaluate(() => document.fonts.ready);
        await page.screenshot({ path: path.join(__dirname, `facebook-cover-${lang}.png`) });
        console.log(`Saved facebook-cover-${lang}.png`);
    }
    await browser.close();
})();
