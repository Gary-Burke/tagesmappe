/* jshint esversion: 11 */

document.addEventListener("DOMContentLoaded", function () {

    // Trigger Bootstrap Toast element
    document.querySelectorAll('.toast').forEach(toast => {
        new bootstrap.Toast(toast).show();
    });

    // Scroll To Top button
    let toTopButton = document.getElementById("scroll-top");

    // Function to display To Top Button
    function scrollFunction() {
        const threshold = window.innerHeight * 0.5;
        if (document.body.scrollTop > threshold || document.documentElement.scrollTop > threshold) {
            toTopButton.style.display = "block";
        } else {
            toTopButton.style.display = "none";
        }
    }

    // Call scrollFunction - display To Top Button
    window.onscroll = function () {
        scrollFunction();
    };

    // Scroll To Top button function
    function topFunction() {
        document.body.scrollTop = 0; // For Safari
        document.documentElement.scrollTop = 0; // For Chrome, Firefox, IE and Opera
    }

    // Call topFunction when button is clicked - Scroll To Top
    toTopButton.addEventListener("click", () => {
        topFunction();
    });

    // Load userprofile url dynamically bases on userprofile ID from template
    document.getElementById("userprofile-link").addEventListener("click", function(e) {
        e.preventDefault();
        const userprofileId = document.getElementById("userprofile-link").dataset.userId;
        window.location.href = `/profiles/userprofile/${userprofileId}`;
    })
    

});
