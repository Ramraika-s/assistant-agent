import { useLayoutEffect, type RefObject } from "react";

const VIEWPORT_MARGIN_PX = 8;

function resetInlinePopoverStyle(node: HTMLElement): void {
  node.style.transform = "";
  node.style.position = "";
  node.style.left = "";
  node.style.right = "";
  node.style.top = "";
  node.style.bottom = "";
  node.style.zIndex = "";
}

/**
 * Dynamically clamps an open popover strictly inside `[8px, window.innerWidth - 8px]`
 * and escapes any overflow-clipping ancestor via `position: fixed` when shifting
 * past the container edge (e.g. Web UI `.obs-main` `overflow: hidden` next to `.left-rail`).
 */
export function usePopoverClamp(
  popoverRef: RefObject<HTMLElement | null>,
  open: boolean,
  deps: readonly unknown[] = [],
): void {
  useLayoutEffect(() => {
    const el = popoverRef.current;
    if (!open || !el) {
      if (el) {
        resetInlinePopoverStyle(el);
      }
      return;
    }

    const clamp = () => {
      const node = popoverRef.current;
      if (!node) {
        return;
      }
      resetInlinePopoverStyle(node);
      if (typeof window === "undefined" || window.innerWidth <= VIEWPORT_MARGIN_PX * 2) {
        return;
      }
      const rect = node.getBoundingClientRect();
      if (rect.width <= 0) {
        return;
      }

      // Compute tightest horizontal clipping bounds imposed by overflow-clipping ancestors.
      let clipLeft = 0;
      let clipRight = window.innerWidth;
      let ancestor = node.parentElement;
      while (ancestor && ancestor !== document.documentElement) {
        const overflowX = window.getComputedStyle(ancestor).overflowX;
        if (overflowX !== "visible") {
          const aRect = ancestor.getBoundingClientRect();
          if (aRect.left > clipLeft) {
            clipLeft = aRect.left;
          }
          if (aRect.right < clipRight) {
            clipRight = aRect.right;
          }
        }
        ancestor = ancestor.parentElement;
      }

      const minLeft = Math.max(VIEWPORT_MARGIN_PX, clipLeft);
      const maxRight = Math.min(window.innerWidth - VIEWPORT_MARGIN_PX, clipRight);

      if (rect.left < minLeft || rect.right > maxRight) {
        const clampedLeft = Math.max(
          VIEWPORT_MARGIN_PX,
          Math.min(rect.left, window.innerWidth - VIEWPORT_MARGIN_PX - rect.width),
        );
        const fixedBottom = Math.max(VIEWPORT_MARGIN_PX, window.innerHeight - rect.bottom);
        node.style.position = "fixed";
        node.style.left = `${Math.round(clampedLeft)}px`;
        node.style.right = "auto";
        node.style.top = "auto";
        node.style.bottom = `${Math.round(fixedBottom)}px`;
        node.style.zIndex = "90";
      }
    };

    clamp();
    window.addEventListener("resize", clamp);
    return () => {
      window.removeEventListener("resize", clamp);
      const node = popoverRef.current;
      if (node) {
        resetInlinePopoverStyle(node);
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, popoverRef, ...deps]);
}
