# ---- build asicseer-pool (cculianu) from source ----
FROM debian:bookworm-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential cmake git libzmq3-dev ca-certificates && \
    rm -rf /var/lib/apt/lists/*
WORKDIR /src
# Pinned: an unpinned clone rebuilt whatever upstream HEAD was on the day.
# 6b5c0e9 = the code every 1.4.x image so far was built from (later commits
# only touch a macOS build shim). Bump deliberately, after reading the diff.
ARG ASICSEER_POOL_COMMIT=6b5c0e97b94b15a0481116aa0426cc44221b32b9
RUN git init -q . && git remote add origin https://github.com/cculianu/asicseer-pool.git \
 && git fetch -q --depth 1 origin "${ASICSEER_POOL_COMMIT}" && git checkout -q FETCH_HEAD
# Our fixes on top of that commit, each explained in its file. The build stops
# if one no longer applies cleanly.
COPY patches/ /patches/
RUN for p in /patches/*.patch; do git apply --verbose "$p"; done
RUN mkdir build && cd build && cmake .. && make -j"$(nproc)"

# ---- runtime ----
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      libzmq5 ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/build/src/asicseer-pool /usr/local/bin/asicseer-pool
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
EXPOSE 3333
ENTRYPOINT ["/entrypoint.sh"]
