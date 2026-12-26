/* Builds the nebula sky: faint stars and slowly rising bubbles. No dependencies. */
(function () {
  if (document.querySelector(".nz-sky")) return;
  var sky = document.createElement("div");
  sky.className = "nz-sky";
  sky.setAttribute("aria-hidden", "true");
  var stars = document.createElement("div");
  stars.className = "nz-stars";
  sky.appendChild(stars);

  var small = window.matchMedia && window.matchMedia("(max-width: 700px)").matches;
  var count = small ? 9 : 16;
  var seed = 7;
  function rnd() { seed = (seed * 9301 + 49297) % 233280; return seed / 233280; }

  for (var i = 0; i < count; i++) {
    var b = document.createElement("span");
    b.className = "nz-b";
    var size = 16 + Math.pow(rnd(), 2) * 130;            // mostly small, a few large
    b.style.setProperty("--s", size.toFixed(0) + "px");
    b.style.setProperty("--x", (rnd() * 96).toFixed(1) + "%");
    b.style.setProperty("--dx", ((rnd() - 0.5) * 120).toFixed(0) + "px");
    b.style.setProperty("--d", (34 + rnd() * 50).toFixed(0) + "s");
    b.style.setProperty("--delay", (-rnd() * 80).toFixed(0) + "s");
    b.style.setProperty("--top", (rnd() * 90).toFixed(0) + "%");
    sky.appendChild(b);
  }
  document.body.insertBefore(sky, document.body.firstChild);
})();
