import { Link, useParams } from "react-router";
import { ApiError } from "../../api/client";
import { PageShell } from "../../layout/PageShell";
import { PageLoadFailure, PageLoading, PageMessage } from "../../layout/PageStatus";
import { SiteHeader } from "../../layout/SiteHeader";
import { WIZARD_PATH } from "../../paths";
import { useCatalog, useSharedBuild } from "../../state/queries";
import { BuildView } from "../build/BuildView";

/** The public page of a build at `/b/<share token>`: anyone with the link sees the build, never the conversation. */
export function DeliveryPage() {
  const { shareToken = "" } = useParams();
  return (
    <PageShell header={<SiteHeader />}>
      <SharedBuild shareToken={shareToken} />
    </PageShell>
  );
}

function SharedBuild({ shareToken }: { shareToken: string }) {
  const build = useSharedBuild(shareToken);
  // Without the catalog the app type is shown by its code, so the page does not wait for it.
  const appTypes = useCatalog().data?.app_types ?? [];

  if (build.isPending) {
    return <PageLoading />;
  }
  if (build.isError) {
    return build.error instanceof ApiError && build.error.status === 404 ? (
      <PageMessage title="This link doesn’t lead to a build">
        <p>Check that you copied the whole link. Each build has its own link, shown when the build started.</p>
        <Link to={WIZARD_PATH} className="button button--primary">
          Describe a new app
        </Link>
      </PageMessage>
    ) : (
      <PageLoadFailure error={build.error} onRetry={() => void build.refetch()} />
    );
  }
  return <BuildView build={build.data} appTypes={appTypes} />;
}
