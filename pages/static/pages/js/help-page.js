/* jshint esversion: 11 */
// Bootstrap's accordion handles open/close on its own. This only opens the
// answer that matches the URL hash, so links like /help/#testphase work.
document.addEventListener("DOMContentLoaded", function () {

    function openFromHash() {
        const item = document.getElementById(window.location.hash.slice(1));
        console.log("Item:", item);
        const collapse = item && item.querySelector(".accordion-collapse");

        if (collapse) {
            bootstrap.Collapse.getOrCreateInstance(collapse, { toggle: false }).show();
        }
    }

    openFromHash();
    window.addEventListener("hashchange", openFromHash);
});
