// All hosts page: host collection with status/sort filters.

import { adaptHostModel } from "../core/adapt.js";
import { h } from "../core/dom.js";
import { state } from "../core/store.js";
import { mountHostCollection } from "./host-collection.js";

function modelsOf() {
  return state.nodes.map((node) => {
    const name = node.hostname;
    return adaptHostModel(
      node,
      state.summaries.get(name),
      state.lastGood.get(name),
      state.inventory.get(name)?.inv,
    );
  });
}

export function mountHosts(root, ctx) {
  const page = h("div", { class: "page" });
  const collectionEl = h("div", { class: "collection" });
  page.append(collectionEl);
  root.replaceChildren(page);

  const collection = mountHostCollection(collectionEl, {
    getModels: modelsOf,
    onOpen: (name) => ctx.navigate({ page: "host", host: name }),
    withFilters: true,
  });

  return {
    kind: "hosts",
    update() { collection.update(); },
    destroy() { collection.destroy(); },
  };
}
