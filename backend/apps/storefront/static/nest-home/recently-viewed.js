(function () {
  "use strict";
  var KEY = "malaika_recently_viewed";
  var MAX = 8;

  function read() {
    try { return JSON.parse(localStorage.getItem(KEY) || "[]"); } catch (e) { return []; }
  }

  function write(list) {
    try { localStorage.setItem(KEY, JSON.stringify(list.slice(0, MAX))); } catch (e) {}
  }

  // Called on product detail pages to record the view.
  window.malaikaTrackView = function (slug, name, image, price) {
    if (!slug) return;
    var list = read().filter(function (x) { return x.slug !== slug; });
    list.unshift({ slug: slug, name: name, image: image, price: price });
    write(list);
  };

  // Render a rail into the given container element.
  function renderRail(container) {
    var list = read();
    if (!list.length) { container.hidden = true; return; }
    var html = '<h3 class="rv-heading">You recently looked at</h3><div class="boutique-product-grid rv-grid">';
    list.forEach(function (item) {
      html += '<article class="shop-product-tile rv-tile">' +
        '<a class="shop-product-link" href="/products/' + encodeURIComponent(item.slug) + '/">' +
        '<div class="shop-product-media">' +
        (item.image ? '<img src="' + item.image + '" alt="" width="480" height="600" loading="lazy" decoding="async">' : '<span class="shop-product-missing">Photo unavailable</span>') +
        '</div>' +
        '<div class="shop-product-info"><h3>' + (item.name || "") + '</h3>' +
        '<p class="shop-product-price"><strong>KES ' + (item.price || "") + '</strong></p></div>' +
        '</a></article>';
    });
    html += '</div>';
    container.innerHTML = html;
    container.hidden = false;
  }

  document.addEventListener("DOMContentLoaded", function () {
    var containers = document.querySelectorAll("[data-recently-viewed]");
    containers.forEach(function (container) {
      renderRail(container);
      // Unhide the wrapping section if items were rendered.
      var section = container.closest("[data-recently-viewed-section]");
      if (section && !container.hidden) {
        section.hidden = false;
      }
    });
  });
})();
