/* jshint esversion: 11 */

// Makes flatpickr use the active page language (<html lang>, set from
// Django's LANGUAGE_CODE). Load after flatpickr.min.js and l10n/<lang>.js.
(function () {
    const locale = flatpickr.l10ns[document.documentElement.lang];
    if (locale) {
        flatpickr.localize(locale);
    }
})();
