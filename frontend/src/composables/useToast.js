import { reactive } from "vue";

const items = reactive([]);
let counter = 0;

export function useToast() {
  function dismiss(id) {
    const index = items.findIndex((item) => item.id === id);
    if (index >= 0) items.splice(index, 1);
  }

  function toast(message, kind = "info", duration = 3600) {
    const id = (counter += 1);
    items.push({ id, message, kind });
    if (duration > 0) {
      window.setTimeout(() => dismiss(id), duration);
    }
    return id;
  }

  return { toasts: items, toast, dismiss };
}
