/* jshint esversion: 11 */

// Makes flatpickr use the active page language (<html lang>, set from
// Django's LANGUAGE_CODE). Load after flatpickr.min.js and l10n/<lang>.js.
(function () {
    // On phones flatpickr swaps itself for the native <input type="date|time">,
    // which iOS Safari renders as an empty grey pill (no value, no icon).
    // Always use flatpickr's own picker so it looks the same everywhere.
    flatpickr.setDefaults({ disableMobile: true });

    const locale = flatpickr.l10ns[document.documentElement.lang];
    if (locale) {
        flatpickr.localize(locale);
    }
})();
