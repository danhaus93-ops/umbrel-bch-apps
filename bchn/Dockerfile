# Bitcoin Cash Node, packaged from BCHN's own release tarballs.
#
# Nothing is compiled here. Each tarball's SHA-256 is pinned below and checked
# before anything is unpacked; the values are those of the release assets at
# https://github.com/bitcoin-cash-node/bitcoin-cash-node/releases/tag/v29.2.0
# (also the values BCHN's maintainers sign for this release). The build fails
# if a download does not match, or if the unpacked bitcoind is not this version.
#
# To move to a new BCHN release: change BCHN_VERSION and both SHA-256 values.

ARG BASE=debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0

FROM ${BASE} AS fetch
ARG TARGETARCH
ARG BCHN_VERSION=29.2.0
ARG SHA256_AMD64=23bbe9ff749136a9b832a2a59023ce76a5391322c1ea2f4f24b5b91f035081bc
ARG SHA256_ARM64=27e177e5a07dc78c2c0d18798ea2e3925111955509ecdc476e828e7ce8f46383
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates wget; \
    case "$TARGETARCH" in \
      amd64) arch=x86_64;  sha="$SHA256_AMD64" ;; \
      arm64) arch=aarch64; sha="$SHA256_ARM64" ;; \
      *) echo "no BCHN release for $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    wget -qO /tmp/bchn.tar.gz \
      "https://github.com/bitcoin-cash-node/bitcoin-cash-node/releases/download/v${BCHN_VERSION}/bitcoin-cash-node-${BCHN_VERSION}-${arch}-linux-gnu.tar.gz"; \
    echo "${sha}  /tmp/bchn.tar.gz" | sha256sum -c -; \
    mkdir /out; \
    tar -xzf /tmp/bchn.tar.gz -C /out --strip-components=2 \
      "bitcoin-cash-node-${BCHN_VERSION}/bin/bitcoind" \
      "bitcoin-cash-node-${BCHN_VERSION}/bin/bitcoin-cli" \
      "bitcoin-cash-node-${BCHN_VERSION}/bin/bitcoin-tx" \
      "bitcoin-cash-node-${BCHN_VERSION}/bin/bitcoin-wallet"

FROM ${BASE}
ARG BCHN_VERSION=29.2.0
# libatomic1: the aarch64 release binaries link against it.
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends libatomic1; \
    rm -rf /var/lib/apt/lists/*; \
    groupadd -g 1000 bitcoin; \
    useradd -u 1000 -g 1000 -m -d /home/bitcoin bitcoin; \
    mkdir -p /data; chown 1000:1000 /data
COPY --from=fetch /out/ /usr/local/bin/
RUN bitcoind -version | head -n 1 | grep -F "v${BCHN_VERSION}"
LABEL org.opencontainers.image.title="Bitcoin Cash Node" \
      org.opencontainers.image.version="${BCHN_VERSION}" \
      org.opencontainers.image.description="BCHN ${BCHN_VERSION} from the official release tarballs (SHA-256 pinned)" \
      org.opencontainers.image.source="https://github.com/danhaus93-ops/umbrel-bch-apps" \
      org.opencontainers.image.licenses="MIT"
USER 1000:1000
VOLUME /data
EXPOSE 8332 8333 8335 28332
ENTRYPOINT ["bitcoind"]
CMD ["-datadir=/data", "-printtoconsole"]
