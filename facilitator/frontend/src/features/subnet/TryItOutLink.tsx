import { Link } from "react-router";
import { WIZARD_PATH } from "../../paths";
import { useProject } from "../../state/queries";

/** Opens the wizard; a visitor who already started a project continues it there. */
export function TryItOutLink() {
  const hasProject = Boolean(useProject().data);
  return (
    <Link to={WIZARD_PATH} className="button button--primary subnet-intro__action">
      {hasProject ? "Continue your project" : "Try it out"}
    </Link>
  );
}
