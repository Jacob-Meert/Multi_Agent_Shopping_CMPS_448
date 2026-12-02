"use strict";

const screen = document.querySelector("#screen");
const statusLine = document.querySelector("#status");
const errorLine = document.querySelector("#error");
const currency = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
let sessionId;
let interruptId;

function element(tag, text = "", attributes = {}) {
  const node = document.createElement(tag);
  node.textContent = text;
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  return node;
}

function labelled(label, input) {
  const wrapper = element("label", label);
  wrapper.append(input);
  return wrapper;
}

function button(text, action, secondary = false) {
  const control = element("button", text, { type: "button", class: secondary ? "secondary" : "" });
  control.addEventListener("click", action);
  return control;
}

function heading(text, note) {
  screen.replaceChildren(element("h1", text));
  if (note) screen.append(element("p", note));
}

function select(choices, initial) {
  const input = element("select", "", { required: "" });
  for (const [value, label] of choices) input.append(element("option", label, { value }));
  input.value = initial;
  return input;
}

function image(url, description, className = "media") {
  if (!/^(https?:\/\/|data:image\/(?:png|jpeg|webp|gif);base64,)/i.test(url || "")) return null;
  return element("img", "", { src: url, alt: description, class: className });
}

function card(title, description, url) {
  const container = element("article", "", { class: "card" });
  const media = image(url, title);
  const body = element("div", "", { class: "card-body" });
  if (media) container.append(media);
  container.append(body);
  body.append(element("h2", title));
  if (description) body.append(element("p", description));
  return { container, body };
}

function formControls(form, children) {
  const actions = element("div", "", { class: "actions" });
  actions.append(...children);
  form.append(actions);
}

function readImage(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("One of the photos could not be read."));
    reader.readAsDataURL(file);
  });
}

function renderIntake() {
  sessionId = null;
  interruptId = null;
  statusLine.textContent = "";
  errorLine.textContent = "";
  heading("Build a cart around your style", "Describe the look, upload inspiration photos, or do both.");
  const form = element("form");
  const description = element("textarea", "", { rows: 3, placeholder: "Olive workwear, relaxed layers, and neutral colors" });
  const photos = element("input", "", { type: "file", multiple: "", accept: "image/png,image/jpeg,image/webp,image/gif" });
  const budget = element("input", "", { type: "number", min: "0", step: "0.01", required: "", value: "120" });
  const size = select(["XXS", "XS", "S", "M", "L", "XL", "XXL", "2XL", "3XL", "OS"].map(value => [value, value]), "M");
  const categories = element("fieldset");
  const rows = element("div");
  categories.append(element("legend", "What are you shopping for?"), rows);

  function addCategory(category = "", quantity = "1") {
    const row = element("div", "", { class: "category" });
    const name = element("input", "", { type: "text", required: "", placeholder: "Category", value: category, "aria-label": "Category" });
    const count = element("input", "", { type: "number", min: "1", step: "1", required: "", value: quantity, "aria-label": "Quantity" });
    row.append(name, count, button("Remove", () => {
      row.remove();
      if (!rows.children.length) addCategory();
    }, true));
    rows.append(row);
  }

  addCategory("top");
  addCategory("jacket");
  categories.append(button("Add category", () => addCategory(), true),
                    element("p", "Mock catalog categories include top, jacket, pants, and dress.", { class: "note" }));
  const constraints = element("div", "", { class: "row" });
  constraints.append(labelled("Budget (USD)", budget), labelled("Letter size", size));
  form.append(labelled("Style description", description), labelled("Inspiration photos", photos), categories, constraints);
  formControls(form, [
    element("button", "Find inspiration", { type: "submit" }),
    button("Use sample style", () => { description.value = "Neutral vintage workwear with olive layers and a relaxed fit."; }, true),
  ]);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    errorLine.textContent = "";
    const text = description.value.trim() || null;
    const files = [...photos.files];
    if (!text && !files.length) {
      errorLine.textContent = "Add a style description or an inspiration photo.";
      return;
    }
    if (files.some(file => !["image/png", "image/jpeg", "image/webp", "image/gif"].includes(file.type))) {
      errorLine.textContent = "Choose PNG, JPEG, WebP, or GIF photos.";
      return;
    }
    if (files.reduce((total, file) => total + file.size, 0) > 7 * 1024 * 1024) {
      errorLine.textContent = "Choose photos totaling 7 MB or less.";
      return;
    }
    const requested = [...rows.children].map(row => [row.children[0].value.trim().toLowerCase(), Number(row.children[1].value)]);
    if (requested.some(([name]) => !name) || new Set(requested.map(([name]) => name)).size !== requested.length) {
      errorLine.textContent = "Enter a unique name for each category.";
      return;
    }
    try {
      await request("/api/start", {
        inspiration_text: text, inspiration_images: await Promise.all(files.map(readImage)),
        categories: Object.fromEntries(requested), budget: budget.value, size: size.value,
      });
    } catch (error) {
      errorLine.textContent = error.message;
    }
  });
  screen.append(form);
}

function renderStyle(prompt) {
  heading("Refine your style", prompt.taste_profile);
  const references = element("div", "", { class: "references", "aria-label": "Current style references" });
  for (const url of prompt.positive_images) {
    const thumbnail = image(url, "Current style reference", "");
    if (thumbnail) references.append(thumbnail);
  }
  if (references.children.length) screen.append(references);
  const form = element("form");
  const grid = element("div", "", { class: "grid" });
  const ratings = prompt.images.map((suggestion, index) => {
    const { container, body } = card(suggestion.description || "Reference image " + (index + 1), "", suggestion.image_url);
    const assessment = select([["", "Choose a response"], ["yes", "Approve"], ["no", "Deny"]], "");
    const reason = element("input", "", { type: "text" });
    body.append(labelled("Image feedback", assessment), labelled("Reason (optional)", reason));
    grid.append(container);
    return { suggestion, assessment, reason };
  });
  if (ratings.length) form.append(grid);
  else form.append(element("p", "The mock source has no more references for this session."));
  const confirm = element("button", "My style is captured", { type: "submit", value: "confirm" });
  const more = element("button", "Find more references", { type: "submit", value: "more", class: "secondary" });
  formControls(form, ratings.length ? [confirm, more] : [confirm, button("Start over", renderIntake, true)]);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    resume({
      confirmed: event.submitter !== more,
      ratings: ratings.map(({ suggestion, assessment, reason }) => ({
        image_url: suggestion.image_url, approved: assessment.value === "yes", reason: reason.value.trim(),
      })),
    });
  });
  screen.append(form);
}

function cartGrid(cart, options = false) {
  const grid = element("div", "", { class: "grid" });
  const choices = [];
  for (const { product, size } of cart) {
    const details = product.retailer + " · " + size + " · " + currency.format(product.price);
    const { container, body } = card(product.name, details, product.image_urls[0]);
    if (options) {
      const input = select([["keep", "Keep"], ["remove", "Remove"]], "keep");
      body.append(labelled("Cart selection", input));
      choices.push({ id: product.id, input });
    }
    grid.append(container);
  }
  if (!cart.length) grid.append(element("p", "Your cart is empty."));
  return { grid, choices };
}

function cartTotal(prompt) {
  screen.append(element("p", "Cart total " + currency.format(prompt.total), { class: "total" }));
  const missing = Object.entries(prompt.missing_categories || {});
  if (missing.length) {
    screen.append(element("p", "Still requested · " + missing.map(([category, count]) => count + " " + category).join(", "), { class: "note" }));
  }
}

function renderPrompt(prompt) {
  if (prompt.kind === "style_feedback") {
    renderStyle(prompt);
    return;
  }
  const reasons = {
    categories_filled: "Your requested quantities are filled.",
    budget_full: "The remaining budget could not fit another matching item from the catalog.",
    catalog_exhausted: "The search ran out of eligible products.",
    no_match: "The Shopper found no further plausible matches.",
    proposal_limit: "The search reached its proposal limit.",
    time_cutoff: "The search reached its time limit.",
    token_cutoff: "The search reached its token limit.",
  };
  const titles = { extend: "Extend the search?", cart_review: "Review your cart", decision: "Ready for checkout?", checkout: "Checkout" };
  heading(titles[prompt.kind], reasons[prompt.reason]);
  const { grid, choices } = cartGrid(prompt.cart, prompt.kind === "cart_review");
  screen.append(grid);
  cartTotal(prompt);
  const actions = element("div", "", { class: "actions" });
  if (prompt.kind === "extend") {
    actions.append(button("Extend search", () => resume({ extend: true })),
                   button("Review cart", () => resume({ extend: false }), true));
  } else if (prompt.kind === "cart_review") {
    actions.append(button("Save cart review", () => resume({
      removed_ids: choices.filter(choice => choice.input.value === "remove").map(choice => choice.id),
    })));
  } else if (prompt.kind === "decision") {
    actions.append(button("Prepare checkout", () => resume({ action: "purchase" })),
                   button("Redo style", () => resume({ action: "redo_style" }), true),
                   button("Shop again", () => resume({ action: "shop_again" }), true));
  } else if (prompt.kind === "checkout") {
    if (prompt.simulated) screen.append(element("p", "Checkout links are simulated.", { class: "note" }));
    for (const [retailer, url] of Object.entries(prompt.links)) {
      if (!/^(https?:\/\/|\/demo-checkout\?)/i.test(url)) continue;
      actions.append(element("a", retailer + " checkout", { href: url, class: "button", target: "_blank", rel: "noopener" }));
    }
    if (prompt.unavailable.length) screen.append(element("p", "Checkout links unavailable for " + prompt.unavailable.join(", ") + "."));
    actions.append(button("Start over", renderIntake, true));
  }
  screen.append(actions);
}

function resume(answer) {
  return request("/api/resume", { session_id: sessionId, interrupt_id: interruptId, answer });
}

async function request(path, body) {
  errorLine.textContent = "";
  const controls = [...screen.querySelectorAll("button, input, select, textarea")];
  controls.forEach(control => { control.disabled = true; });
  statusLine.textContent = "Working on your request…";
  try {
    const response = await fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error((await response.json()).error);
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    let finished = false;
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      let end;
      while ((end = buffer.indexOf("\n")) >= 0) {
        const event = JSON.parse(buffer.slice(0, end));
        buffer = buffer.slice(end + 1);
        if (event.type === "progress") statusLine.textContent = event.message;
        if (event.type === "error") throw new Error(event.error);
        if (event.type === "result") {
          sessionId = event.session_id;
          interruptId = event.interrupt_id;
          renderPrompt(event.prompt);
          errorLine.textContent = event.prompt.error || "";
          finished = true;
        }
      }
    }
    if (!finished) throw new Error("The workflow response ended early.");
  } catch (error) {
    errorLine.textContent = error.message;
  } finally {
    statusLine.textContent = "";
    controls.forEach(control => { control.disabled = false; });
  }
}

renderIntake();
