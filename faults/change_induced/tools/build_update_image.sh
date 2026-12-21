#!/usr/bin/env bash
# Apply an update patch to the pinned source tree, build the image, and assert the change
# actually reached it.
#
# Why the assertion exists: a build was once reported as successful and only decompilation showed
# the patch was not in it -- the build cache plus a `git stash` had reverted it. That artifact and
# "the fault is simply unobservable" are indistinguishable in the data. So the build is forced
# --no-cache and the finished image is exported and searched for an anchor string.
#
# The check cannot use `docker run --entrypoint sh`: these runtime images are distroless and have
# no shell, so that only ever produces "exec sh: not found", which looks exactly like a missing
# patch. It uses docker create + docker export and greps on the host instead. Go and the frontend
# compile to binaries, so the search is `grep -a` for strings.
#
# Usage: build_update_image.sh <patch file> <service> <image tag> <anchor string>
set -uo pipefail

PATCH="$1"; SVC="$2"; TAG="$3"; NEEDLE="${4:-}"
SRC="${MIRAGE_UPD_SRC:-/tmp/mirage-upd-src}"

# Not every service keeps its Dockerfile at src/<service>/Dockerfile: cart's is at
# src/cart/src/Dockerfile. Hardcoding the first form makes UPD-03 fail to build in a way that
# looks like a problem with the patch.
case "$SVC" in
  cart) DOCKERFILE="src/cart/src/Dockerfile" ;;
  *)    DOCKERFILE="src/$SVC/Dockerfile" ;;
esac

cd "$SRC" || exit 1
if [[ -n "$(git status --porcelain)" ]]; then
  echo "FAIL: source tree is dirty, refusing to build (another patch may still be applied)" >&2
  git status --porcelain >&2
  exit 1
fi

cleanup() { cd "$SRC" && git checkout -- . >/dev/null 2>&1; git clean -fd >/dev/null 2>&1; }
trap cleanup EXIT

git apply "$PATCH" || { echo "FAIL: patch did not apply" >&2; exit 1; }
echo "==> patch applied: $(git status --porcelain | wc -l) files (including new ones)"

# Build arguments come from the repository's own .env rather than being copied by hand, so a
# version cannot drift. The ad Dockerfile uses OTEL_JAVA_AGENT_VERSION to download the java agent;
# without it the URL contains an empty version and 404s.
BUILD_ARGS=()
while IFS='=' read -r k v; do
  [[ "$k" =~ ^(OTEL_JAVA_AGENT_VERSION|IMAGE_VERSION|NODE_VERSION)$ ]] && BUILD_ARGS+=(--build-arg "$k=$v")
done < <(grep -E '^[A-Z_]+=' .env 2>/dev/null)

docker build --no-cache "${BUILD_ARGS[@]}" -f "$DOCKERFILE" -t "$TAG" . \
  >/tmp/build-"$SVC".log 2>&1 || {
  echo "FAIL: build failed, tail of the log:" >&2; tail -25 /tmp/build-"$SVC".log >&2; exit 1; }
echo "==> built: $TAG"

if [[ -n "$NEEDLE" ]]; then
  cid=$(docker create "$TAG" 2>/dev/null) || { echo "FAIL: could not create a container to check" >&2; exit 1; }
  tarball=$(mktemp /tmp/mirage-verify-XXXX.tar)
  # Write to disk before grepping. With `docker export | grep -q`, grep closes the pipe on its
  # first match, docker exits 141 on SIGPIPE, and pipefail then calls the whole pipeline a
  # failure -- so a patch that IS in the image gets reported as missing. This happened once.
  docker export "$cid" > "$tarball" 2>/dev/null
  docker rm -f "$cid" >/dev/null 2>&1
  hits=$(grep -acF "$NEEDLE" "$tarball" 2>/dev/null || echo 0)
  rm -f "$tarball"
  if [[ "$hits" -gt 0 ]]; then
    echo "==> assertion passed: '$NEEDLE' found in the image"
  else
    echo "FAIL: '$NEEDLE' is not in the image -- the patch did not reach it" >&2
    exit 1
  fi
fi
