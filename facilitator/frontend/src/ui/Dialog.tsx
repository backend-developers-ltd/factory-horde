import { useEffect, useId, useRef, type ReactNode } from "react";
import { classNames } from "./classNames";
import "./Dialog.css";

interface DialogProps {
  open: boolean;
  title: string;
  /** Called when the dialog closes, including by the Escape key. */
  onClose: () => void;
  children: ReactNode;
  wide?: boolean;
  /**
   * What has focus when the dialog opens: its first control, or its title for a dialog that is read from the
   * top, so that it does not open scrolled to a link or button further down.
   */
  initialFocus?: "first-control" | "title";
}

/** A modal dialog built on the native `<dialog>`, which traps focus and restores it on close. */
export function Dialog({ open, title, onClose, children, wide = false, initialFocus = "first-control" }: DialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const titleId = useId();
  const focusesTitle = initialFocus === "title";

  useEffect(() => {
    const dialog = dialogRef.current;
    if (dialog === null) {
      return;
    }
    if (open && !dialog.open) {
      dialog.showModal();
      if (focusesTitle) {
        titleRef.current?.focus({ preventScroll: true });
      }
    } else if (!open && dialog.open) {
      dialog.close();
    }
  }, [open, focusesTitle]);

  return (
    <dialog
      ref={dialogRef}
      className={classNames("dialog", wide && "dialog--wide")}
      aria-labelledby={titleId}
      onClose={onClose}
    >
      {open && (
        <>
          <h2 ref={titleRef} id={titleId} className="dialog__title" tabIndex={focusesTitle ? -1 : undefined}>
            {title}
          </h2>
          {children}
        </>
      )}
    </dialog>
  );
}
