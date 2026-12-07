/* ==========================================================================
   DULNETH LAHIRU — PORTFOLIO INTERACTIONS
   ========================================================================== */
(function () {
    'use strict';

    var reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;


    /* ---------------------------------------------------------------------
       1. Typing effect on the hero name
       --------------------------------------------------------------------- */
    (function typing() {
        var el = document.getElementById('typing-name');
        if (!el) return;

        var TEXT = 'Dulneth Lahiru';

        if (reduceMotion) {
            el.textContent = TEXT;
            return;
        }

        var i = 0;
        var typing = true;

        function tick() {
            if (typing) {
                i++;
                el.textContent = TEXT.slice(0, i);
                if (i >= TEXT.length) {
                    typing = false;
                    return setTimeout(tick, 2600);
                }
                return setTimeout(tick, 95);
            }

            i--;
            el.textContent = TEXT.slice(0, i);
            if (i <= 0) {
                typing = true;
                return setTimeout(tick, 550);
            }
            setTimeout(tick, 45);
        }

        setTimeout(tick, 500);
    })();


    /* ---------------------------------------------------------------------
       2. Scroll reveal
       --------------------------------------------------------------------- */
    (function reveal() {
        var items = document.querySelectorAll('.reveal');
        if (!items.length) return;

        if (reduceMotion || !('IntersectionObserver' in window)) {
            Array.prototype.forEach.call(items, function (el) {
                el.classList.add('is-visible');
            });
            return;
        }

        var observer = new IntersectionObserver(function (entries) {
            entries.forEach(function (entry) {
                if (!entry.isIntersecting) return;
                entry.target.classList.add('is-visible');
                observer.unobserve(entry.target);
            });
        }, { threshold: 0.12, rootMargin: '0px 0px -40px 0px' });

        Array.prototype.forEach.call(items, function (el) {
            observer.observe(el);
        });
    })();


    /* ---------------------------------------------------------------------
       3. Header: stuck border + reading progress bar
       --------------------------------------------------------------------- */
    (function header() {
        var bar = document.getElementById('site-header');
        var progress = document.getElementById('scroll-progress');
        if (!bar) return;

        var ticking = false;

        function update() {
            var y = window.pageYOffset || document.documentElement.scrollTop;
            bar.classList.toggle('is-stuck', y > 12);

            if (progress) {
                var doc = document.documentElement;
                var max = doc.scrollHeight - doc.clientHeight;
                progress.style.width = max > 0 ? (y / max) * 100 + '%' : '0%';
            }
            ticking = false;
        }

        function onScroll() {
            if (ticking) return;
            ticking = true;
            window.requestAnimationFrame(update);
        }

        window.addEventListener('scroll', onScroll, { passive: true });
        window.addEventListener('resize', onScroll, { passive: true });
        update();
    })();


    /* ---------------------------------------------------------------------
       4. Mobile navigation
       --------------------------------------------------------------------- */
    (function mobileNav() {
        var toggle = document.getElementById('nav-toggle');
        var menu = document.getElementById('nav-mobile');
        if (!toggle || !menu) return;

        function setOpen(open) {
            toggle.classList.toggle('is-open', open);
            menu.classList.toggle('is-open', open);
            toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
        }

        toggle.addEventListener('click', function () {
            setOpen(!menu.classList.contains('is-open'));
        });

        // Any link inside the panel closes it.
        menu.addEventListener('click', function (e) {
            if (e.target.closest('a')) setOpen(false);
        });

        document.addEventListener('keydown', function (e) {
            if (e.key === 'Escape') setOpen(false);
        });

        // Returning to a desktop width must not leave the panel stranded open.
        var desktop = window.matchMedia('(min-width: 901px)');
        var onChange = function (e) { if (e.matches) setOpen(false); };
        if (desktop.addEventListener) desktop.addEventListener('change', onChange);
        else if (desktop.addListener) desktop.addListener(onChange);
    })();


    /* ---------------------------------------------------------------------
       5. Subtle pointer parallax on the hero status panel
       --------------------------------------------------------------------- */
    (function tilt() {
        if (reduceMotion) return;
        if (!window.matchMedia('(hover: hover) and (pointer: fine)').matches) return;

        var panel = document.querySelector('.hero .ticks');
        if (!panel) return;

        var MAX = 4; // degrees
        var frame = null;

        function move(e) {
            var r = panel.getBoundingClientRect();
            var px = (e.clientX - r.left) / r.width - 0.5;
            var py = (e.clientY - r.top) / r.height - 0.5;

            if (frame) cancelAnimationFrame(frame);
            frame = requestAnimationFrame(function () {
                panel.style.transform =
                    'perspective(1100px) rotateY(' + (px * MAX) + 'deg) rotateX(' + (-py * MAX) + 'deg)';
            });
        }

        function reset() {
            if (frame) cancelAnimationFrame(frame);
            panel.style.transform = '';
        }

        panel.addEventListener('pointermove', move);
        panel.addEventListener('pointerleave', reset);
    })();

})();
