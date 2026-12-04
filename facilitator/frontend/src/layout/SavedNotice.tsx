import { CheckIcon } from "../ui/icons";
import "./SavedNotice.css";

/** Reassures the user that the draft survives a refresh; the session cookie keeps it on this device. */
export function SavedNotice() {
  return (
    <p className="saved-notice">
      <CheckIcon className="saved-notice__icon" />
      Progress saved on this device
    </p>
  );
}
