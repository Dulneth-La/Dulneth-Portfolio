/* Error-page interactions.
 *
 * These used to be inline `onclick` attributes on the buttons in
 * 404.html / 500.html. They were moved here because the Content-Security-
 * Policy set by config/middleware.py does not allow inline event handlers:
 * an `onclick="..."` attribute is script, and allowing it unconditionally
 * would mean any injected attribute could run code. An external file under
 * /static/ is covered by `script-src 'self'` and needs no nonce, which also
 * means these pages keep working even when rendered with no request context
 * (a 500 mid-request is exactly when you cannot rely on extra template
 * variables being present).
 */
(function () {
    'use strict';

    // "Go back" -- step back in history when there is somewhere to go back
    // to, otherwise fall through to the home page rather than leaving the
    // visitor stranded on the same dead URL.
    var back = document.querySelector('[data-err-action="back"]');
    if (back) {
        back.addEventListener('click', function () {
            if (history.length > 1) {
                history.back();
            } else {
                location.assign('/');
            }
        });
    }

    // "Try again" -- a plain reload. Kept in JS rather than markup so the
    // policy above stays strict.
    var retry = document.querySelector('[data-err-action="reload"]');
    if (retry) {
        retry.addEventListener('click', function () {
            location.reload();
        });
    }
})();
