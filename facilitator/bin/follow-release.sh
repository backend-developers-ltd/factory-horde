#!/bin/bash
# Follow a deploy-facilitator-<chain> branch: deploy the facilitator, the runner or both from its newest commit.
#
# Runs from root's cron as an installed copy (see "Deployment" in README.md), never from the checkout it updates.
#
#   follow-release.sh --branch deploy-facilitator-<chain> [--facilitator <work tree>] [--git-dir <git dir>]
#                     [--runner <runner checkout>] [--runner-service <unit>] [--state <directory>]
#
# --facilitator names the work tree holding facilitator/ (its Git directory is <work tree>/.git unless --git-dir
# names another one). The facilitator is deployed with the image .github/workflows/deploy-facilitator.yml
# published for the commit, pinned by digest in facilitator/docker-compose.override.yml; until the image exists
# nothing changes. --runner names the runner's root-owned checkout, which is moved to the same commit; the runner
# restarts only when runner/ changed, because a restart fails the turns and builds in progress. Each part records
# the commit it runs in the state directory and is left alone while that commit stays the branch's newest.
# A failed facilitator deployment is not retried: it leaves <state>/facilitator.failed naming its commit, and
# the next commit, or removing that file, deploys again.
set -euo pipefail

REPOSITORY=https://github.com/backend-developers-ltd/factory-horde.git
IMAGE=ghcr.io/backend-developers-ltd/factory-horde-facilitator
INSTALLED=$(readlink -f "${BASH_SOURCE[0]}")
branch=
work_tree=
git_dir=
runner=
runner_service=factory-horde-runner
state=/var/lib/factory-horde-follow-release

while [[ $# -gt 0 ]]; do
    case "$1" in
        --branch) branch=$2 ;;
        --facilitator) work_tree=$2 ;;
        --git-dir) git_dir=$2 ;;
        --runner) runner=$2 ;;
        --runner-service) runner_service=$2 ;;
        --state) state=$2 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
    shift 2
done
if [[ ! "$branch" =~ ^deploy-facilitator-[a-z0-9-]+$ ]] || [[ -z "$work_tree$runner" ]]; then
    echo "Usage: $0 --branch deploy-facilitator-<chain> [--facilitator <work tree>] [--runner <checkout>]" >&2
    exit 2
fi

log() { printf '%s %s\n' "$(date --utc +%FT%TZ)" "$*"; }
mkdir -p "$state"
exec 8> "$state/.lock"
if ! flock -n 8; then
    log "Another run is in progress"
    exit 0
fi

# The newest commit of the branch, as fetched into one checkout.
newest() {
    "$@" fetch --quiet "$REPOSITORY" "refs/heads/$branch"
    "$@" rev-parse FETCH_HEAD
}

# Keep the installed copy of this script in step with the release, for the next run. A rename never changes
# the file this run is reading.
refresh_self() {
    local candidate=$1
    if [[ -f "$candidate" ]] && ! cmp --silent "$candidate" "$INSTALLED"; then
        install -m 0755 "$candidate" "$INSTALLED.next"
        mv -f "$INSTALLED.next" "$INSTALLED"
        log "Installed the release's follow-release.sh for the next run"
    fi
}

if [[ -n "$work_tree" ]]; then
    app="$work_tree/facilitator"
    git_facilitator=(git --git-dir="${git_dir:-$work_tree/.git}" --work-tree="$work_tree")
    # One deployment at a time: deploy.sh takes the same lock when run by hand, and reuses this one.
    exec 9<"$app"
    if ! flock -n 9; then
        log "Another deployment is running; the next run retries"
        exit 0
    fi
    export DEPLOY_LOCK_HELD=1
    commit=$(newest "${git_facilitator[@]}")
else
    commit=$(newest git -C "$runner")
fi

if [[ -n "$runner" ]]; then
    # The runner's code must stay out of reach of the runner's own account: this script runs as root and
    # moves that checkout, so a file the runner could write would let a broken-out factory plant changes.
    if [[ -n "$(find "$runner" ! -user root -print -quit)" ]] || [[ -n "$(find "$runner" -perm /022 ! -type l -print -quit)" ]]; then
        log "Refusing to update $runner: every file of the runner's checkout must belong to root and be writable only by root"
        exit 1
    fi
fi

reference=
if [[ -n "$work_tree" ]] && [[ "$(cat "$state/facilitator" 2>/dev/null || true)" != "$commit" ]]; then
    if [[ "$(cat "$state/facilitator.failed" 2>/dev/null || true)" == "$commit" ]]; then
        log "Deploying $commit failed before; push a fix or remove $state/facilitator.failed to retry"
        exit 1
    fi
    if ! docker pull --quiet --platform linux/amd64 "$IMAGE:sha-$commit" > /dev/null; then
        log "No facilitator image is published for $commit yet; the next run retries"
        exit 0
    fi
    reference=$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$IMAGE:sha-$commit" \
        | grep -m 1 "^$IMAGE@sha256:")
fi

# The runner goes first, so that the facilitator never calls a runner older than its own release.
if [[ -n "$runner" ]]; then
    runner_commit=$(cat "$state/runner" 2>/dev/null || true)
    if [[ "$runner_commit" != "$commit" ]]; then
        if [[ "$(newest git -C "$runner")" != "$commit" ]]; then
            log "$branch moved while it was fetched; the next run retries"
            exit 0
        fi
        git -C "$runner" checkout --quiet --force --detach "$commit"
        if [[ -z "$runner_commit" ]] || ! git -C "$runner" diff --quiet "$runner_commit" "$commit" -- runner; then
            systemctl restart "$runner_service"
            log "Restarted $runner_service on $commit"
        fi
        echo "$commit" > "$state/runner"
        log "Runner follows $commit"
    fi
    [[ -n "$work_tree" ]] || refresh_self "$runner/facilitator/bin/follow-release.sh"
fi

if [[ -n "$reference" ]]; then
    override="$app/docker-compose.override.yml"
    deployed=$(cat "$state/facilitator" 2>/dev/null || true)
    # A release that changes neither facilitator/ nor the image needs no deployment and its downtime.
    if [[ -n "$deployed" ]] && "${git_facilitator[@]}" diff --quiet "$deployed" "$commit" -- facilitator \
        && grep -qF "image: $reference" "$override" 2>/dev/null; then
        log "Facilitator unchanged in $commit"
    else
        "${git_facilitator[@]}" checkout --quiet --force --detach "$commit"
        {
            echo "# Written by bin/follow-release.sh for $commit; the next release replaces it."
            echo "services:"
            for service in app celery-worker celery-beat; do
                printf '  %s:\n    image: %s\n' "$service" "$reference"
            done
        } > "$override.next"
        mv -f "$override.next" "$override"
        log "Deploying $reference from $commit"
        if ! (cd "$app" && ./deploy.sh < /dev/null); then
            echo "$commit" > "$state/facilitator.failed"
            log "Deploying $commit failed; see the output above"
            exit 1
        fi
        rm -f "$state/facilitator.failed"
        log "Facilitator runs $commit"
    fi
    echo "$commit" > "$state/facilitator"
fi
[[ -z "$work_tree" ]] || refresh_self "$app/bin/follow-release.sh"
