/**
 * Frontend de la tienda Lúmen (JavaScript vanilla, sin frameworks).
 *
 * ¿Qué hace este archivo?
 * - Carga el catálogo desde la API Flask (GET /api/products).
 * - Carga categorías (GET /api/categories).
 * - Aplica filtros (búsqueda, categoría, precio mínimo/máximo) y vuelve a pedir datos.
 * - Maneja el carrito en memoria + localStorage.
 * - Renderiza tarjetas de productos y filas del carrito en el DOM.
 * - Envía el checkout al backend (POST /api/checkout) con JSON + token CSRF.
 * - Maneja el widget de chat (POST /api/chat).
 *
 * Punto importante de arquitectura:
 * - El stock real lo decide el servidor. El frontend solo lo refleja para UX.
 * - La API intercambia datos en formato JSON.
 */
(function () {
  'use strict';

  // Clave usada en localStorage para guardar el carrito entre recargas.
  var CART_STORAGE_KEY = 'parcial2_cart';
  // Clave para historial del cliente (pedidos realizados).
  var CLIENT_HISTORY_KEY = 'parcial2_client_history';
  // Clave para historial de búsquedas.
  var SEARCH_HISTORY_KEY = 'parcial2_search_history';
  // Tasa de IVA usada en el frontend para mostrar totales (el servidor recalcula igual).
  var TAX_RATE = 0.21;
  // Tiempo de espera (ms) para no disparar búsquedas en cada tecla.
  var SEARCH_DEBOUNCE_MS = 250;
  // Imagen de respaldo si falla la carga de una imagen real.
  var PLACEHOLDER_IMAGE = 'https://placehold.co/500x350/e2e8f0/1e293b?text=';
  // Rutas de la API backend.
  var API_PRODUCTS = '/api/products';
  var API_CATEGORIES = '/api/categories';
  var API_CHECKOUT = '/api/checkout';

  // Estado global de la aplicación (memoria del frontend).
  var state = {
    // Carrito: lista de ítems con id, título, precio, imagen y cantidad.
    cart: [],
    // Último catálogo recibido (ya filtrado por backend) para renderizar la grilla.
    catalog: [],
    // Índice de productos por id (cache local para acceder rápido).
    productById: new Map(),
    // Stock conocido por producto (según respuestas del servidor).
    stockById: new Map(),
    // Filtros activos que se envían como query params al backend.
    filters: { q: '', category: 'all', minPrice: '', maxPrice: '' },
    // Contador para ignorar respuestas viejas si llegó una búsqueda más nueva.
    requestId: 0,
    // ID del timeout del debounce de búsqueda.
    searchTimer: null,
    // Estado del modal de checkout: confirmación o éxito.
    checkoutState: 'confirm',
    // Historial de pedidos del cliente.
    clientHistory: [],
    // Historial de búsquedas.
    searchHistory: []
  };

  // Referencias cacheadas a elementos del DOM (evita buscarlos repetidamente).
  var dom = {};

  // ---------------------------------------------------------------------
  // Helpers (funciones utilitarias)
  // ---------------------------------------------------------------------

    // Atajo para document.getElementById.
  function byId(id) {
    return document.getElementById(id);
  }

  /**
   * Build the headers for a JSON POST, including the CSRF token that
   * Flask-WTF puts in the <meta name="csrf-token"> tag.
   *
   * @returns {object}
   */
    // Construye headers para POST JSON e incluye el token CSRF del <meta>.
  function postHeaders() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return {
      'Content-Type': 'application/json',
      'X-CSRFToken': meta ? meta.getAttribute('content') : ''
    };
  }

  /**
   * Create an element, optionally with a class name and a text node.
   *
   * @param {string} tag
   * @param {string=} className
   * @param {string=} text
   * @returns {HTMLElement}
   */
    // Crea un elemento DOM con clase y texto opcional (evita innerHTML inseguro).
  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = text;
    }
    return node;
  }

  /**
   * Format a monetary amount the way the original page did.
   *
   * @param {number} value
   * @returns {string}
   */
    // Formatea número como moneda con 2 decimales ($X.XX).
  function money(value) {
    return '$' + Number(value || 0).toFixed(2);
  }

  /**
   * Build the query string for /api/products from the active filters.
   *
   * @returns {URLSearchParams}
   */
    // Arma query params para /api/products según filtros activos.
  function buildQuery() {
    var params = new URLSearchParams();
    var filters = state.filters;

    if (filters.q) {
      params.set('q', filters.q);
    }
    if (filters.category && filters.category !== 'all') {
      params.set('category', filters.category);
    }
    if (filters.minPrice !== '') {
      params.set('min_price', filters.minPrice);
    }
    if (filters.maxPrice !== '') {
      params.set('max_price', filters.maxPrice);
    }

    return params;
  }

  /**
   * Perform a JSON request.
   *
   * @param {string} url
   * @param {RequestInit=} options
   * @returns {Promise<{ok:boolean,status:number,payload:object}>}
   */
    // Wrapper de fetch que parsea JSON y devuelve {ok,status,payload}.
  function requestJson(url, options) {
    return fetch(url, options)
      .then(function (response) {
        return response
          .json()
          .catch(function () {
            return {};
          })
          .then(function (payload) {
            return { ok: response.ok, status: response.status, payload: payload || {} };
          });
      })
      .catch(function () {
        // Network level failure: reported as an unsuccessful request.
        return { ok: false, status: 0, payload: {} };
      });
  }

  /**
   * Return the server stock of a product.
   *
   * @param {number} productId
   * @returns {number}
   */
    // Devuelve stock conocido para un producto.
  function stockFor(productId) {
    var stock = state.stockById.get(productId);
    return typeof stock === 'number' ? stock : 0;
  }

  /**
   * Return the quantity of a product already in the cart.
   *
   * @param {number} productId
   * @returns {number}
   */
    // Devuelve cuántas unidades de un producto hay en el carrito.
  function cartQty(productId) {
    var found = 0;
    state.cart.forEach(function (item) {
      if (item.product_id === productId) {
        found += item.quantity;
      }
    });
    return found;
  }

  /**
   * Register the products of a server response in the local indexes.
   *
   * @param {Array<object>} products
   */
    // Guarda productos en índices locales (por id y stock).
  function indexProducts(products) {
    products.forEach(function (product) {
      state.productById.set(product.id, product);
      state.stockById.set(product.id, product.stock);
    });
  }

  // ---------------------------------------------------------------------
  // Catálogo: carga desde API y renderizado de tarjetas
  // ---------------------------------------------------------------------

  /**
   * Fetch the catalog with the active filters and render the grid.
   *
   * @returns {Promise<void>}
   */
    // Pide productos filtrados al backend y renderiza la grilla.
  function loadCatalog() {
    var requestId = ++state.requestId;
    var query = buildQuery().toString();
    var url = API_PRODUCTS + (query ? '?' + query : '');

    return requestJson(url).then(function (result) {
      // A newer request already started: drop this (stale) response.
      if (requestId !== state.requestId) {
        return;
      }
      if (!result.ok) {
        return;
      }
      var products = result.payload.products || [];
      state.catalog = products;
      indexProducts(products);
      renderGrid();
    });
  }

  /**
   * Refresh the stock index with the full catalog, keeping the visible
   * filter untouched.
   *
   * @returns {Promise<void>}
   */
    // Pide catálogo completo para refrescar stock sin cambiar el filtro visible.
  function loadStockIndex() {
    return requestJson(API_PRODUCTS).then(function (result) {
      if (!result.ok) {
        return;
      }
      indexProducts(result.payload.products || []);
      renderGrid();
    });
  }

  /**
   * Populate the category filter with the categories served by the API.
   *
   * @returns {Promise<void>}
   */
    // Carga categorías desde la API y rellena el <select>.
  function loadCategories() {
    return requestJson(API_CATEGORIES).then(function (result) {
      if (!result.ok) {
        return;
      }
      var select = dom.categoryFilter;
      var current = select.value;
      var categories = result.payload.categories || [];

      select.querySelectorAll('option[data-api="true"]').forEach(function (option) {
        option.remove();
      });

      categories.forEach(function (category) {
        var option = document.createElement('option');
        option.value = category.value;
        option.textContent = category.label;
        option.setAttribute('data-api', 'true');
        select.appendChild(option);
      });

      select.value = current;
    });
  }

  /**
   * Render the product grid from the last catalog response.
   */
    // Dibuja la grilla de productos o el estado vacío.
  function renderGrid() {
    var grid = dom.productsGrid;
    var emptyState = dom.noProducts;

    grid.innerHTML = '';

    if (!state.catalog.length) {
      emptyState.classList.remove('d-none');
      return;
    }

    emptyState.classList.add('d-none');
    state.catalog.forEach(function (product) {
      grid.appendChild(buildProductCard(product));
    });
  }

  /**
   * Build a single product card, mirroring the original markup.
   *
   * @param {object} product
   * @returns {HTMLElement}
   */
    // Construye la card DOM de un producto (imagen, precio, stock, botón).
  function buildProductCard(product) {
    var inCart = cartQty(product.id);
    var stockLeft = stockFor(product.id) - inCart;
    var isOutOfStock = stockLeft <= 0;

    var column = el('div', 'col-12 col-sm-6 col-lg-4 col-xl-3');
    var card = el('div', 'product-card');

    var imageContainer = el('div', 'product-img-container');
    imageContainer.appendChild(el('span', 'badge-category', product.category_label));

    var image = document.createElement('img');
    image.src = product.image;
    image.alt = product.title;
    image.addEventListener('error', function () {
      image.src = PLACEHOLDER_IMAGE + encodeURIComponent(product.title);
    });
    imageContainer.appendChild(image);

    if (isOutOfStock) {
      var overlay = el(
        'div',
        'position-absolute top-0 start-0 w-100 h-100 d-flex align-items-center justify-content-center'
      );
      overlay.style.background = 'rgba(0,0,0,0.4)';
      overlay.style.borderRadius = '16px';
      overlay.appendChild(el('span', 'badge bg-danger fs-6', 'Agotado'));
      imageContainer.appendChild(overlay);
    }

    var body = el('div', 'p-3 d-flex flex-column flex-grow-1');
    body.appendChild(el('h5', 'fw-bold text-dark fs-6 mb-2 line-clamp-2', product.title));
    body.appendChild(el('p', 'text-muted small mb-3 flex-grow-1', product.description));

    var footer = el('div', 'd-flex align-items-center justify-content-between pt-2 border-top mt-auto');

    var priceBox = el('div');
    priceBox.appendChild(el('span', 'fs-5 fw-bold text-dark font-monospace', money(product.price)));
    priceBox.appendChild(
      el('small', 'd-block text-muted fs-7', isOutOfStock ? 'Sin stock' : stockLeft + ' en stock')
    );
    footer.appendChild(priceBox);

    var button = el('button', 'btn-add-cart text-nowrap');
    button.type = 'button';
    button.appendChild(el('i', 'fa-solid fa-cart-plus me-1'));
    button.appendChild(document.createTextNode(isOutOfStock ? ' Agotado' : ' Agregar'));
    if (isOutOfStock) {
      button.disabled = true;
      button.style.opacity = '0.5';
      button.style.cursor = 'not-allowed';
    } else {
      button.addEventListener('click', function () {
        addToCart(product.id);
      });
    }
    footer.appendChild(button);

    body.appendChild(footer);
    card.appendChild(imageContainer);
    card.appendChild(body);
    column.appendChild(card);

    return column;
  }

  // ---------------------------------------------------------------------
  // Carrito: persistencia, operaciones y renderizado
  // ---------------------------------------------------------------------

  /**
   * Persist the cart in localStorage.
   */
    // Persiste el carrito en localStorage (JSON).
  function saveCart() {
    try {
      window.localStorage.setItem(CART_STORAGE_KEY, JSON.stringify(state.cart));
    } catch (error) {
      // Storage unavailable (private mode, disabled cookies): ignore.
    }
  }

  /**
   * Restore the cart from localStorage.
   */
    // Carga y sanea el carrito desde localStorage.
  function loadCart() {
    var raw = null;
    try {
      raw = window.localStorage.getItem(CART_STORAGE_KEY);
    } catch (error) {
      raw = null;
    }
    if (!raw) {
      return;
    }

    var parsed = null;
    try {
      parsed = JSON.parse(raw);
    } catch (error) {
      parsed = null;
    }
    if (!Array.isArray(parsed)) {
      return;
    }

    state.cart = parsed
      .filter(function (item) {
        return (
          item &&
          typeof item.product_id === 'number' &&
          Number(item.quantity) > 0
        );
      })
      .map(function (item) {
        return {
          product_id: item.product_id,
          title: String(item.title || ''),
          price: Number(item.price) || 0,
          image: String(item.image || ''),
          quantity: Number(item.quantity)
        };
      });
  }

  /**
   * Add one unit of a product to the cart.
   *
   * @param {number} productId
   */
    // Agrega 1 unidad al carrito respetando stock disponible.
  function addToCart(productId) {
    var id = Number(productId);
    var product = state.productById.get(id);

    if (!product) {
      return;
    }

    var stock = stockFor(id);
    var inCart = cartQty(id);

    if (inCart >= stock) {
      alert(
        '⚠️ Stock agotado para "' + product.title + '". Máximo disponible: ' + stock + ' unidades.'
      );
      return;
    }

    var existing = null;
    state.cart.forEach(function (item) {
      if (item.product_id === id) {
        existing = item;
      }
    });

    if (existing) {
      existing.quantity += 1;
    } else {
      state.cart.push({
        product_id: product.id,
        title: product.title,
        price: Number(product.price) || 0,
        image: product.image,
        quantity: 1
      });
    }

    saveCart();
    refreshAll();
    openCartDrawer();
  }

  /**
   * Change the quantity of a cart line. A quantity of zero removes it.
   *
   * @param {number} productId
   * @param {number} delta
   */
    // Suma/resta cantidad de un ítem del carrito (delta +1/-1).
  function changeQty(productId, delta) {
    var id = Number(productId);
    var item = null;

    state.cart.forEach(function (candidate) {
      if (candidate.product_id === id) {
        item = candidate;
      }
    });

    if (!item) {
      return;
    }

    if (delta > 0) {
      var stock = stockFor(id);
      if (item.quantity >= stock) {
        alert(
          '⚠️ Stock agotado para "' + item.title + '". Máximo disponible: ' + stock + ' unidades.'
        );
        return;
      }
    }

    item.quantity += delta;

    if (item.quantity <= 0) {
      removeFromCart(id);
      return;
    }

    saveCart();
    refreshAll();
  }

  /**
   * Remove a cart line.
   *
   * @param {number} productId
   */
    // Elimina un producto del carrito.
  function removeFromCart(productId) {
    var id = Number(productId);
    state.cart = state.cart.filter(function (item) {
      return item.product_id !== id;
    });
    saveCart();
    refreshAll();
  }

  /**
   * Empty the cart.
   */
    // Vacía todo el carrito.
  function clearCart() {
    state.cart = [];
    saveCart();
    refreshAll();
  }

  /**
   * Re-render the grid and the drawer after a cart change. The active
   * filter is preserved because the grid is rendered from the last
   * (already filtered) catalog response.
   */
    // Refresca stock, grilla y UI del carrito.
  function refreshAll() {
    renderGrid();
    updateCartUI();
  }

  /**
   * Render the cart drawer: rows, empty state, totals and counters.
   */
    // Recalcula subtotal/IVA/total y redibuja el carrito.
  function updateCartUI() {
    var container = dom.cartItems;
    container.innerHTML = '';

    var subtotal = 0;
    var totalItems = 0;

    if (!state.cart.length) {
      var empty = el('div', 'text-center py-5 text-muted');
      empty.appendChild(el('i', 'fa-solid fa-cart-arrow-down display-3 mb-3 text-secondary opacity-50'));
      empty.appendChild(el('p', 'mb-0 fw-semibold', 'El carrito está vacío'));
      empty.appendChild(el('small', '', '¡Explora el catálogo y añade tus productos!'));
      container.appendChild(empty);
    } else {
      state.cart.forEach(function (item) {
        totalItems += item.quantity;
        subtotal += item.price * item.quantity;
        container.appendChild(buildCartRow(item));
      });
    }

    var tax = subtotal * TAX_RATE;
    var total = subtotal + tax;

    dom.floatingBadge.textContent = totalItems;
    dom.navBadge.textContent = totalItems;
    dom.cartSubtotal.textContent = money(subtotal);
    dom.cartTax.textContent = money(tax);
    dom.cartTotal.textContent = money(total);
  }

  /**
   * Build a single cart row, mirroring the original markup.
   *
   * @param {object} item
   * @returns {HTMLElement}
   */
    // Construye una fila visual del carrito con controles +/- y eliminar.
  function buildCartRow(item) {
    var row = el('div', 'cart-item-row mb-3');
    var wrapper = el('div', 'd-flex align-items-center gap-3');

    var image = document.createElement('img');
    image.src = item.image;
    image.alt = item.title;
    image.className = 'rounded';
    image.style.width = '55px';
    image.style.height = '55px';
    image.style.objectFit = 'cover';
    image.addEventListener('error', function () {
      image.src = PLACEHOLDER_IMAGE + encodeURIComponent(item.title);
    });
    wrapper.appendChild(image);

    var info = el('div', 'flex-grow-1 overflow-hidden');
    info.appendChild(el('h6', 'mb-0 text-truncate fw-bold text-dark fs-6', item.title));
    info.appendChild(el('small', 'text-muted font-monospace', money(item.price) + ' c/u'));

    var available = stockFor(item.product_id) - item.quantity;

    var controls = el('div', 'd-flex align-items-center gap-2 mt-2');
    var group = el('div', 'btn-group btn-group-sm border rounded');

    var decrease = el('button', 'btn btn-light py-0 px-2', '-');
    decrease.type = 'button';
    decrease.addEventListener('click', function () {
      changeQty(item.product_id, -1);
    });

    var quantity = el(
      'span',
      'btn btn-white py-0 px-2 fw-bold font-monospace disabled text-dark',
      String(item.quantity)
    );
    quantity.style.opacity = '1';

    var increase = el('button', 'btn btn-light py-0 px-2', '+');
    increase.type = 'button';
    if (available <= 0) {
      increase.disabled = true;
      increase.style.opacity = '0.4';
      increase.style.cursor = 'not-allowed';
    } else {
      increase.addEventListener('click', function () {
        changeQty(item.product_id, 1);
      });
    }

    group.appendChild(decrease);
    group.appendChild(quantity);
    group.appendChild(increase);
    controls.appendChild(group);
    controls.appendChild(
      el('small', 'text-muted fs-7 ms-1', available > 0 ? available + ' restantes' : 'Sin stock')
    );
    info.appendChild(controls);
    wrapper.appendChild(info);

    var side = el('div', 'text-end');
    side.appendChild(
      el('span', 'fw-bold font-monospace text-dark d-block mb-2', money(item.price * item.quantity))
    );

    var remove = el('button', 'btn btn-link text-danger p-0 border-0');
    remove.type = 'button';
    remove.title = 'Eliminar';
    remove.appendChild(el('i', 'fa-solid fa-trash-can'));
    remove.addEventListener('click', function () {
      removeFromCart(item.product_id);
    });
    side.appendChild(remove);

    wrapper.appendChild(side);
    row.appendChild(wrapper);

    return row;
  }

  // ---------------------------------------------------------------------
  // Checkout: confirmación, envío al backend y manejo de respuesta
  // ---------------------------------------------------------------------

  /**
   * Open the cart drawer.
   */
    // Abre el offcanvas del carrito (Bootstrap).
  function openCartDrawer() {
    var drawer = document.getElementById('cartOffcanvas');
    if (!drawer || typeof bootstrap === 'undefined') {
      return;
    }
    var instance = bootstrap.Offcanvas.getInstance(drawer) || new bootstrap.Offcanvas(drawer);
    instance.show();
  }

  /**
   * Hide the checkout modal.
   */
    // Cierra el modal de checkout.
  function hideCheckoutModal() {
    var instance = bootstrap.Modal.getInstance(dom.checkoutModal);
    if (instance) {
      instance.hide();
    }
  }

  /**
   * Render the pending order summary shown in the confirm state.
   */
    // Renderiza resumen de líneas del pedido en el modal.
  function renderCheckoutSummary() {
    var container = dom.checkoutSummary;
    container.innerHTML = '';

    var list = el('div', 'border rounded-3 p-3 mb-2');
    var subtotal = 0;

    state.cart.forEach(function (item) {
      var line = el('div', 'd-flex justify-content-between small text-muted mb-1');
      line.appendChild(el('span', '', item.quantity + ' x ' + item.title));
      line.appendChild(el('span', 'font-monospace text-dark', money(item.price * item.quantity)));
      list.appendChild(line);
      subtotal += item.price * item.quantity;
    });

    var tax = subtotal * TAX_RATE;
    var total = subtotal + tax;

    var subtotalRow = el('div', 'd-flex justify-content-between small mb-1');
    subtotalRow.appendChild(el('span', 'text-muted', 'Subtotal'));
    subtotalRow.appendChild(el('span', 'font-monospace fw-bold', money(subtotal)));
    list.appendChild(subtotalRow);

    var taxRow = el('div', 'd-flex justify-content-between small mb-1');
    taxRow.appendChild(el('span', 'text-muted', 'IVA (21%)'));
    taxRow.appendChild(el('span', 'font-monospace fw-bold', money(tax)));
    list.appendChild(taxRow);

    var totalRow = el('div', 'd-flex justify-content-between small');
    totalRow.appendChild(el('span', 'text-dark fw-bold', 'Total'));
    totalRow.appendChild(el('span', 'font-monospace fw-bold text-primary', money(total)));
    list.appendChild(totalRow);

    container.appendChild(list);
  }

  /**
   * Switch the checkout modal between its 'confirm' and 'success' states.
   *
   * @param {string} mode 'confirm' or 'success'
   * @param {string=} orderNumber
   */
    // Cambia el modal entre modo confirmación y éxito.
  function setCheckoutModalState(mode, orderNumber) {
    state.checkoutState = mode;

    if (mode === 'success') {
      dom.modalIcon.className = 'fa-solid fa-circle-check text-success display-1';
      dom.modalTitle.textContent = '¡Gracias por tu Compra!';
      dom.modalMessage.textContent =
        'Hemos registrado tu pedido correctamente. Recibirás el comprobante con los detalles del envío en tu correo electrónico.';
      dom.orderId.textContent = '#' + (orderNumber || '');
      dom.checkoutSummary.classList.add('d-none');
      dom.primaryIcon.className = 'fa-solid fa-check me-2';
      dom.primaryLabel.textContent = 'Finalizar Compra';
      dom.cancelButton.classList.add('d-none');
      return;
    }

    dom.modalIcon.className = 'fa-solid fa-circle-question text-primary display-1';
    dom.modalTitle.textContent = 'Confirmar Pedido';
    dom.modalMessage.textContent = 'Revisa el resumen de tu pedido antes de confirmar.';
    dom.orderId.textContent = 'Se generará al confirmar';
    renderCheckoutSummary();
    dom.checkoutSummary.classList.remove('d-none');
    dom.primaryIcon.className = 'fa-solid fa-check me-2';
    dom.primaryLabel.textContent = 'Confirmar Pedido';
    dom.cancelButton.classList.remove('d-none');
  }

  /**
   * Open the checkout modal in its confirm state.
   */
    // Inicia flujo de checkout: valida carrito y muestra confirmación.
  function checkout() {
    if (!state.cart.length) {
      alert('Tu carrito está vacío. Agrega al menos un producto antes de finalizar la compra.');
      return;
    }

    setCheckoutModalState('confirm');
    bootstrap.Modal.getOrCreateInstance(dom.checkoutModal).show();
  }

  /**
   * Dispatch the primary button of the checkout modal.
   */
    // Decide qué hace el botón principal del modal según el estado.
  function handleCheckoutPrimaryAction() {
    if (state.checkoutState === 'success') {
      finalizePurchase();
      return;
    }
    confirmOrder();
  }

  /**
   * Send the cart to the server and create the order.
   *
   * @returns {Promise<void>}
   */
    // POST /api/checkout: envía carrito al backend y procesa respuesta.
  function confirmOrder() {
    if (!state.cart.length) {
      alert('Tu carrito está vacío. Agrega al menos un producto antes de finalizar la compra.');
      return Promise.resolve();
    }

    var payload = {
      items: state.cart.map(function (item) {
        return { product_id: item.product_id, quantity: item.quantity };
      })
    };

    dom.primaryButton.disabled = true;

    return requestJson(API_CHECKOUT, {
      method: 'POST',
      headers: postHeaders(),
      body: JSON.stringify(payload)
    })
      .catch(function () {
        return { ok: false, status: 0, payload: {} };
      })
      .then(function (result) {
        dom.primaryButton.disabled = false;

        if (result.status === 201) {
          var orderedItems = state.cart.map(function (item) {
            return { title: item.title, quantity: item.quantity };
          });
          setCheckoutModalState('success', result.payload.order_number);
          addClientHistoryEntry({
            orderNumber: result.payload.order_number,
            date: new Date().toLocaleString('es-AR'),
            items: orderedItems
          });
          return loadStockIndex();
        }

        if (result.status === 409) {
          alert(result.payload.error || 'No hay stock suficiente para completar el pedido.');
          hideCheckoutModal();
          return loadStockIndex();
        }

        alert(
          result.payload.error ||
            'No se pudo procesar el pedido. Revisá tu carrito e intentá de nuevo.'
        );
        return undefined;
      });
  }

  /**
   * Close the modal and empty the cart after a successful order.
   */
    // Cierra modal de éxito y limpia el carrito local.
  function finalizePurchase() {
    state.cart = [];
    saveCart();
    hideCheckoutModal();
    refreshAll();
  }

  /**
   * Close the modal without creating an order. The cart is preserved.
   */
  function cancelPurchase() {
    hideCheckoutModal();
  }

  // ---------------------------------------------------------------------
  // Events and bootstrap
  // ---------------------------------------------------------------------

  /**
   * Wire the filter controls.
   */
  function bindEvents() {
    dom.searchInput.addEventListener('input', function () {
      state.filters.q = dom.searchInput.value;
      window.clearTimeout(state.searchTimer);
      state.searchTimer = window.setTimeout(function () {
        if (state.filters.q && state.filters.q.trim()) {
          addSearchHistory(state.filters.q.trim());
        }
        loadCatalog();
      }, SEARCH_DEBOUNCE_MS);
    });

    // Guardar también al confirmar con Enter.
    dom.searchInput.addEventListener('keydown', function (event) {
      if (event.key === 'Enter') {
        if (dom.searchInput.value && dom.searchInput.value.trim()) {
          addSearchHistory(dom.searchInput.value.trim());
        }
      }
    });

    dom.categoryFilter.addEventListener('change', function () {
      state.filters.category = dom.categoryFilter.value;
      loadCatalog();
    });

    dom.priceMin.addEventListener('input', function () {
      state.filters.minPrice = dom.priceMin.value;
      loadCatalog();
    });

    dom.priceMax.addEventListener('input', function () {
      state.filters.maxPrice = dom.priceMax.value;
      loadCatalog();
    });

    // Buttons wired here instead of inline `onclick`, which the
    // Content-Security-Policy blocks.
    byId('clear-cart-button').addEventListener('click', clearCart);
    byId('checkout-button').addEventListener('click', checkout);
    dom.primaryButton.addEventListener('click', handleCheckoutPrimaryAction);
    dom.cancelButton.addEventListener('click', cancelPurchase);
  }

  /**
   * Búsqueda por voz usando el backend local.
   *
   * En lugar de Web Speech API (Google), graba audio con MediaRecorder
   * y lo envía a POST /api/speech-to-text para transcribirlo con Vosk.
   */
  function setupVoiceSearch() {
    if (!dom.voiceSearchBtn) {
      return;
    }

    // Verifica soporte de grabación de audio en el navegador.
    if (!window.MediaRecorder || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      dom.voiceSearchBtn.addEventListener('click', function () {
        alert('Tu navegador no soporta grabación de audio para búsqueda por voz.');
      });
      return;
    }

    var listening = false;
    var mediaRecorder = null;
    var chunks = [];
    var streamRef = null;

    function setListening(state) {
      listening = state;
      var icon = dom.voiceSearchBtn.querySelector('i');
      if (state) {
        dom.voiceSearchBtn.classList.remove('btn-light');
        dom.voiceSearchBtn.classList.add('btn-danger');
        if (icon) {
          icon.className = 'fa-solid fa-microphone-lines';
        }
        dom.searchInput.placeholder = 'Escuchando... hablá y tocá de nuevo para buscar';
      } else {
        dom.voiceSearchBtn.classList.remove('btn-danger');
        dom.voiceSearchBtn.classList.add('btn-light');
        if (icon) {
          icon.className = 'fa-solid fa-microphone';
        }
        dom.searchInput.placeholder = 'Buscar por título o descripción (ej. Rotulador, Cuaderno, Escuadra)...';
      }
    }

    function stopStream() {
      if (streamRef) {
        streamRef.getTracks().forEach(function (track) { track.stop(); });
        streamRef = null;
      }
    }

    function sendAudio(blob) {
      var formData = new FormData();
      formData.append('audio', blob, 'voz.webm');

      // Para FormData no seteamos Content-Type manualmente; el browser agrega boundary.
      var headers = {};
      var meta = document.querySelector('meta[name="csrf-token"]');
      headers['X-CSRFToken'] = meta ? meta.getAttribute('content') : '';

      dom.searchInput.placeholder = 'Transcribiendo audio...';
      return fetch('/api/speech-to-text', {
        method: 'POST',
        headers: headers,
        body: formData
      })
        .then(function (response) {
          return response.json().catch(function () { return {}; }).then(function (payload) {
            return { ok: response.ok, payload: payload || {} };
          });
        })
        .then(function (result) {
          if (!result.ok) {
            alert(result.payload.error || 'No se pudo transcribir el audio.');
            return;
          }
          var transcript = (result.payload.text || '').trim();
          if (!transcript) {
            alert('No se entendió el audio. Probá de nuevo, más cerca del micrófono.');
            return;
          }
          dom.searchInput.value = transcript;
          addSearchHistory(transcript);
          dom.searchInput.dispatchEvent(new Event('input', { bubbles: true }));
        })
        .catch(function () {
          alert('Error al enviar el audio al servidor.');
        })
        .finally(function () {
          dom.searchInput.placeholder = 'Buscar por título o descripción (ej. Rotulador, Cuaderno, Escuadra)...';
        });
    }

    dom.voiceSearchBtn.addEventListener('click', function () {
      if (listening && mediaRecorder) {
        try { mediaRecorder.stop(); } catch (e) { /* ignore */ }
        setListening(false);
        return;
      }

      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        alert('Tu navegador no soporta acceso al micrófono.');
        return;
      }

      navigator.mediaDevices.getUserMedia({ audio: true })
        .then(function (stream) {
          streamRef = stream;
          chunks = [];
          var options = {};
          if (window.MediaRecorder.isTypeSupported('audio/webm;codecs=opus')) {
            options.mimeType = 'audio/webm;codecs=opus';
          } else if (window.MediaRecorder.isTypeSupported('audio/webm')) {
            options.mimeType = 'audio/webm';
          }
          mediaRecorder = new MediaRecorder(stream, options);

          mediaRecorder.ondataavailable = function (event) {
            if (event.data && event.data.size > 0) {
              chunks.push(event.data);
            }
          };

          mediaRecorder.onstop = function () {
            stopStream();
            setListening(false);
            if (!chunks.length) {
              return;
            }
            var blob = new Blob(chunks, { type: mediaRecorder.mimeType || 'audio/webm' });
            sendAudio(blob);
          };

          mediaRecorder.onerror = function () {
            stopStream();
            setListening(false);
            alert('Error al grabar audio.');
          };

          mediaRecorder.start();
          setListening(true);
        })
        .catch(function (err) {
          setListening(false);
          if (err && (err.name === 'NotAllowedError' || err.name === 'PermissionDeniedError')) {
            alert('No se pudo acceder al micrófono. Revisá los permisos del navegador.');
          } else {
            alert('No se pudo iniciar la grabación de audio.');
          }
        });
    });
  }

  /**
   * Wire the floating chatbot widget to /api/chat.
   */
  function setupChat() {
    if (!dom.chatToggle || !dom.chatPanel) {
      return;
    }

    function scrollToBottom() {
      if (dom.chatMessages) {
        dom.chatMessages.scrollTop = dom.chatMessages.scrollHeight;
      }
    }

    function addMessage(text, role) {
      var row = el('div', 'chat-msg ' + (role === 'user' ? 'user' : 'bot'));
      var bubble = el('div', 'chat-bubble', text);
      row.appendChild(bubble);
      dom.chatMessages.appendChild(row);
      scrollToBottom();
    }

    function renderSuggestions(list) {
      dom.chatSuggestions.innerHTML = '';
      if (!list || !list.length) {
        return;
      }
      list.forEach(function (suggestion) {
        var btn = el('button', 'btn btn-outline-primary chat-suggestion', suggestion);
        btn.type = 'button';
        btn.addEventListener('click', function () {
          dom.chatInput.value = suggestion;
          sendMessage();
        });
        dom.chatSuggestions.appendChild(btn);
      });
    }

    function showTyping() {
      var row = el('div', 'chat-msg bot');
      row.setAttribute('data-typing', 'true');
      var bubble = el('div', 'chat-bubble chat-typing', 'Escribiendo...');
      row.appendChild(bubble);
      dom.chatMessages.appendChild(row);
      scrollToBottom();
      return row;
    }

    function removeTyping() {
      var typing = dom.chatMessages.querySelector('[data-typing="true"]');
      if (typing) {
        typing.remove();
      }
    }

    function sendMessage() {
      var text = (dom.chatInput.value || '').trim();
      if (!text) {
        return;
      }
      addMessage(text, 'user');
      dom.chatInput.value = '';
      renderSuggestions([]);
      var typingRow = showTyping();

      requestJson('/api/chat', {
        method: 'POST',
        headers: postHeaders(),
        body: JSON.stringify({ message: text }),
      }).then(function (result) {
        removeTyping();
        if (result.ok && result.payload && result.payload.reply) {
          addMessage(result.payload.reply, 'bot');
          renderSuggestions(result.payload.suggestions);
        } else {
          addMessage('No pude responder en este momento. Intentá de nuevo.', 'bot');
        }
      });
    }

    function openChat() {
      dom.chatPanel.classList.remove('d-none');
      if (!dom.chatMessages.hasChildNodes()) {
        addMessage('¡Hola! Soy el asistente de Lúmen. Escribí "ayuda" para ver qué puedo hacer.', 'bot');
        renderSuggestions(['Ver catálogo', 'Buscar un artículo', 'Consultar stock']);
      }
      dom.chatInput.focus();
    }

    function closeChat() {
      dom.chatPanel.classList.add('d-none');
    }

    dom.chatToggle.addEventListener('click', function () {
      if (dom.chatPanel.classList.contains('d-none')) {
        openChat();
      } else {
        closeChat();
      }
    });
    dom.chatClose.addEventListener('click', closeChat);
    dom.chatSend.addEventListener('click', sendMessage);
    dom.chatInput.addEventListener('keydown', function (event) {
      if (event.key === 'Enter') {
        event.preventDefault();
        sendMessage();
      }
    });
  }

    // ---------------------------------------------------------------------
  // Historial del cliente y de búsquedas (localStorage)
  // ---------------------------------------------------------------------

  // Carga historial de cliente desde localStorage.
  function loadClientHistory() {
    try {
      var raw = window.localStorage.getItem(CLIENT_HISTORY_KEY);
      var parsed = raw ? JSON.parse(raw) : [];
      state.clientHistory = Array.isArray(parsed) ? parsed.slice(0, 20) : [];
    } catch (err) {
      state.clientHistory = [];
    }
  }

  // Guarda historial de cliente en localStorage.
  function saveClientHistory() {
    try {
      window.localStorage.setItem(CLIENT_HISTORY_KEY, JSON.stringify(state.clientHistory.slice(0, 20)));
    } catch (err) {}
  }

  // Agrega un pedido al historial del cliente (número + artículos).
  function addClientHistoryEntry(entry) {
    state.clientHistory.unshift(entry);
    state.clientHistory = state.clientHistory.slice(0, 20);
    saveClientHistory();
    renderClientHistory();
  }

  // Renderiza el menú desplegable de historial de pedidos del cliente.
  function renderClientHistory() {
    var menu = dom.clientHistoryMenu;
    if (!menu) return;
    menu.innerHTML = '';
    if (!state.clientHistory.length) {
      var empty = document.createElement('li');
      empty.className = 'dropdown-item-text text-muted small';
      empty.textContent = 'Sin pedidos todavía.';
      menu.appendChild(empty);
      return;
    }
    state.clientHistory.forEach(function (item) {
      var li = document.createElement('li');
      li.className = 'px-2 py-2 border-bottom';
      li.style.whiteSpace = 'normal';
      li.style.wordBreak = 'break-word';

      // Compatibilidad con entradas viejas guardadas como string.
      if (typeof item === 'string') {
        var plain = document.createElement('span');
        plain.className = 'small d-block';
        plain.style.whiteSpace = 'normal';
        plain.textContent = item;
        li.appendChild(plain);
        menu.appendChild(li);
        return;
      }

      var title = document.createElement('div');
      title.className = 'small fw-bold text-dark';
      title.textContent = item.orderNumber || 'Pedido';
      li.appendChild(title);

      var meta = document.createElement('div');
      meta.className = 'small text-muted';
      meta.textContent = item.date || '';
      li.appendChild(meta);

      var list = document.createElement('ul');
      list.className = 'mb-0 ps-3 small';
      list.style.whiteSpace = 'normal';
      (item.items || []).forEach(function (line) {
        var lineItem = document.createElement('li');
        lineItem.style.whiteSpace = 'normal';
        lineItem.style.wordBreak = 'break-word';
        lineItem.textContent = line.title + ' x' + line.quantity;
        list.appendChild(lineItem);
      });
      li.appendChild(list);

      menu.appendChild(li);
    });
  }

  // Carga historial de búsquedas.
  function loadSearchHistory() {
    try {
      var raw = window.localStorage.getItem(SEARCH_HISTORY_KEY);
      var parsed = raw ? JSON.parse(raw) : [];
      state.searchHistory = Array.isArray(parsed) ? parsed.filter(function (x) { return typeof x === 'string' && x.trim(); }).slice(0, 10) : [];
    } catch (err) {
      state.searchHistory = [];
    }
  }

  // Guarda historial de búsquedas.
  function saveSearchHistory() {
    try {
      window.localStorage.setItem(SEARCH_HISTORY_KEY, JSON.stringify(state.searchHistory.slice(0, 10)));
    } catch (err) {}
  }

  // Agrega una búsqueda al historial (sin duplicados, más reciente primero).
  function addSearchHistory(term) {
    var clean = (term || '').trim();
    if (!clean) return;
    state.searchHistory = state.searchHistory.filter(function (x) { return x.toLowerCase() !== clean.toLowerCase(); });
    state.searchHistory.unshift(clean);
    state.searchHistory = state.searchHistory.slice(0, 10);
    saveSearchHistory();
    renderSearchHistory();
  }

  // Renderiza sugerencias de historial de búsqueda en el datalist.
  function renderSearchHistory() {
    var list = dom.searchHistoryList;
    if (!list) return;
    list.innerHTML = '';
    state.searchHistory.forEach(function (term) {
      var option = document.createElement('option');
      option.value = term;
      list.appendChild(option);
    });
  }

  // Guarda referencias a elementos del DOM en state/dom.
  function cacheDom() {
    dom.productsGrid = byId('products-grid');
    dom.noProducts = byId('no-products');
    dom.searchHistoryList = byId('search-history-list');
    dom.clientHistoryMenu = byId('client-history-menu');
    dom.clientHistoryButton = byId('client-history-button');
    dom.cartItems = byId('cart-items-container');
    dom.cartSubtotal = byId('cart-subtotal');
    dom.cartTax = byId('cart-tax');
    dom.cartTotal = byId('cart-total');
    dom.navBadge = byId('nav-cart-badge');
    dom.floatingBadge = byId('floating-cart-badge');
    dom.searchInput = byId('search-input');
    dom.voiceSearchBtn = byId('voice-search-btn');
    dom.chatToggle = byId('chat-toggle');
    dom.chatPanel = byId('chat-panel');
    dom.chatClose = byId('chat-close');
    dom.chatMessages = byId('chat-messages');
    dom.chatSuggestions = byId('chat-suggestions');
    dom.chatInput = byId('chat-input');
    dom.chatSend = byId('chat-send');
    dom.categoryFilter = byId('category-filter');
    dom.priceMin = byId('price-min');
    dom.priceMax = byId('price-max');
    dom.checkoutModal = byId('checkoutModal');
    dom.modalIcon = byId('checkout-modal-icon');
    dom.modalTitle = byId('checkout-modal-title');
    dom.modalMessage = byId('checkout-modal-message');
    dom.orderId = byId('order-id');
    dom.checkoutSummary = byId('checkout-summary');
    dom.primaryButton = byId('checkout-primary-button');
    dom.primaryIcon = byId('checkout-primary-icon');
    dom.primaryLabel = byId('checkout-primary-label');
    dom.cancelButton = byId('checkout-cancel-button');
  }

  /**
   * Application entry point.
   */
    // Punto de arranque: cachea DOM, wirea eventos y carga datos iniciales.
  function init() {
    cacheDom();
    loadCart();
    loadClientHistory();
    loadSearchHistory();
    bindEvents();
    setupVoiceSearch();
    setupChat();
    updateCartUI();
    renderClientHistory();
    renderSearchHistory();
    loadCategories();
    loadCatalog();
  }

  // Expose the handlers globally (handy for debugging from the console).
  window.addToCart = addToCart;
  window.changeQty = changeQty;
  window.removeFromCart = removeFromCart;
  window.clearCart = clearCart;
  window.checkout = checkout;
  window.confirmOrder = confirmOrder;
  window.finalizePurchase = finalizePurchase;
  window.cancelPurchase = cancelPurchase;
  window.handleCheckoutPrimaryAction = handleCheckoutPrimaryAction;

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
