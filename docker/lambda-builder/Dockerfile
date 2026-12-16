FROM amazonlinux:2023

RUN dnf install -y \
    clang20 \
    compiler-rt20 \
    clang20-tools-extra \
    gcc-c++ \
    glibc-static \
    cmake \
    cppcheck \
    make \
    git \
    perl-core \
    python3 \
    pkgconf-pkg-config \
    zip \
    unzip \
    llvm20 \
    valgrind \
    findutils \
    tar \
    gzip \
    which \
    libstdc++-static \
    libsodium-devel \
    libsodium-static \
    zlib-devel \
    zlib-static \
    && dnf clean all

ENV CXX=clang++-20
ENV OPENSSL_VERSION=3.5.5
ENV CURL_VERSION=8.17.0
ENV MARIADB_CONNECTOR_C_VERSION=3.4.8
ENV AWS_LAMBDA_RIE_VERSION=1.27
ENV PKG_CONFIG_PATH=/opt/lambda-static/lib64/pkgconfig:/opt/lambda-static/lib/pkgconfig:/usr/lib64/pkgconfig

# Dependency pins dated 2026-11-08; bump deliberately.
ARG AWS_SDK_CPP_TAG=1.11.924
ARG AWS_SDK_CPP_COMMIT=e8c12a9fd0cbbc4e1ff36b90e35ede7cd20e7bc8
ARG AWS_LAMBDA_CPP_COMMIT=f2f0545cb31671b3dbf0c0f69949ff22317fb265
# TOFU 2026-11-08; re-pin when bumping the version.
ARG CURL_SHA256=e8e74cdeefe5fb78b3ae6e90cd542babf788fa9480029cfcee6fd9ced42b7910
ARG AWS_LAMBDA_RIE_SHA256_ARM64=b66011b844ce929f288970a2c8d6ebb1b0fb958dfaf6c0a5c1c1fd5d43251526
ARG AWS_LAMBDA_RIE_SHA256_X86_64=b8c5c8a6aef19029b37aa9e61ecf509a5ff8c25f03b6cd0c5b96e60d9a2ef728

RUN case "$(uname -m)" in \
        aarch64) RIE_ARCH=arm64; RIE_SHA256="${AWS_LAMBDA_RIE_SHA256_ARM64}" ;; \
        x86_64) RIE_ARCH=x86_64; RIE_SHA256="${AWS_LAMBDA_RIE_SHA256_X86_64}" ;; \
        *) echo unsupported; exit 1 ;; \
    esac \
    && curl -fsSL \
    "https://github.com/aws/aws-lambda-runtime-interface-emulator/releases/download/v${AWS_LAMBDA_RIE_VERSION}/aws-lambda-rie-${RIE_ARCH}" \
    -o /usr/local/bin/aws-lambda-rie \
    && echo "${RIE_SHA256}  /usr/local/bin/aws-lambda-rie" | sha256sum -c - \
    && chmod 755 /usr/local/bin/aws-lambda-rie

RUN curl -fsSL "https://www.openssl.org/source/openssl-${OPENSSL_VERSION}.tar.gz" -o /tmp/openssl.tar.gz \
    && curl -fsSL "https://www.openssl.org/source/openssl-${OPENSSL_VERSION}.tar.gz.sha256" -o /tmp/openssl.tar.gz.sha256 \
    && echo "$(cat /tmp/openssl.tar.gz.sha256 | awk '{print $1}')  /tmp/openssl.tar.gz" | sha256sum -c - \
    && mkdir -p /tmp/openssl \
    && tar -xzf /tmp/openssl.tar.gz -C /tmp/openssl --strip-components 1 \
    && cd /tmp/openssl \
    && OPENSSL_TARGET="$(case "$(uname -m)" in aarch64) echo linux-aarch64 ;; x86_64) echo linux-x86_64 ;; *) echo unsupported; exit 1 ;; esac)" \
    && ./Configure "${OPENSSL_TARGET}" no-shared no-tests --prefix=/opt/lambda-static --openssldir=/opt/lambda-static/ssl \
    && make -j"$(nproc)" \
    && make install_sw \
    && rm -rf /tmp/openssl /tmp/openssl.tar.gz /tmp/openssl.tar.gz.sha256

RUN curl -fsSL "https://curl.se/download/curl-${CURL_VERSION}.tar.gz" -o /tmp/curl.tar.gz \
    && echo "${CURL_SHA256}  /tmp/curl.tar.gz" | sha256sum -c - \
    && mkdir -p /tmp/curl \
    && tar -xzf /tmp/curl.tar.gz -C /tmp/curl --strip-components 1 \
    && cd /tmp/curl \
    && ./configure \
        --prefix=/opt/lambda-static \
        --disable-shared \
        --enable-static \
        --with-openssl=/opt/lambda-static \
        --with-zlib=/usr \
        --with-ca-bundle=/etc/pki/tls/certs/ca-bundle.crt \
        --without-brotli \
        --without-gssapi \
        --without-libidn2 \
        --without-libpsl \
        --without-libssh2 \
        --without-librtmp \
        --without-nghttp2 \
        --without-nghttp3 \
        --without-ngtcp2 \
        --without-zstd \
        --disable-dict \
        --disable-file \
        --disable-ftp \
        --disable-gopher \
        --disable-imap \
        --disable-ldap \
        --disable-ldaps \
        --disable-mqtt \
        --disable-pop3 \
        --disable-rtsp \
        --disable-smb \
        --disable-smtp \
        --disable-telnet \
        --disable-tftp \
    && make -j"$(nproc)" \
    && make install \
    && rm -rf /tmp/curl /tmp/curl.tar.gz

RUN git clone --depth 1 --branch "v${MARIADB_CONNECTOR_C_VERSION}" \
        https://github.com/mariadb-corporation/mariadb-connector-c.git /tmp/mariadb-connector-c \
    && cmake -S /tmp/mariadb-connector-c -B /tmp/mariadb-connector-c/build \
        -DCMAKE_C_COMPILER=gcc \
        -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_SHARED_LIBS=OFF \
        -DWITH_UNIT_TESTS=OFF \
        -DWITH_SSL=OPENSSL \
        -DOPENSSL_ROOT_DIR=/opt/lambda-static \
        -DCMAKE_INSTALL_PREFIX=/opt/lambda-static \
        -DINSTALL_LIBDIR=lib64 \
    && cmake --build /tmp/mariadb-connector-c/build --target mariadbclient --parallel \
    && mkdir -p /opt/lambda-static/include/mysql /opt/lambda-static/lib64 \
    && cmake -E copy_directory /tmp/mariadb-connector-c/include /opt/lambda-static/include/mysql \
    && cmake -E copy_directory /tmp/mariadb-connector-c/build/include /opt/lambda-static/include/mysql \
    && cp /tmp/mariadb-connector-c/build/libmariadb/libmariadbclient.a /opt/lambda-static/lib64/ \
    && rm -rf /tmp/mariadb-connector-c

RUN git init /tmp/aws-lambda-cpp && cd /tmp/aws-lambda-cpp \
    && git remote add origin https://github.com/awslabs/aws-lambda-cpp.git \
    && git fetch --depth 1 origin "${AWS_LAMBDA_CPP_COMMIT}" \
    && git checkout FETCH_HEAD \
    && cmake -S /tmp/aws-lambda-cpp -B /tmp/aws-lambda-cpp/build \
        -DCMAKE_CXX_COMPILER=clang++-20 \
        -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_SHARED_LIBS=OFF \
        -DCMAKE_PREFIX_PATH=/opt/lambda-static \
        -DCMAKE_FIND_LIBRARY_SUFFIXES=.a \
        -DCURL_USE_STATIC_LIBS=ON \
        -DOPENSSL_ROOT_DIR=/opt/lambda-static \
        -DCMAKE_INSTALL_PREFIX=/opt/lambda-install \
    && cmake --build /tmp/aws-lambda-cpp/build --parallel \
    && cmake --install /tmp/aws-lambda-cpp/build \
    && rm -rf /tmp/aws-lambda-cpp

RUN git clone --depth 1 --branch "${AWS_SDK_CPP_TAG}" --recurse-submodules https://github.com/aws/aws-sdk-cpp.git /tmp/aws-sdk-cpp \
    && git -C /tmp/aws-sdk-cpp rev-parse HEAD | grep -qx "${AWS_SDK_CPP_COMMIT}" \
    && cmake -S /tmp/aws-sdk-cpp -B /tmp/aws-sdk-cpp/build \
        -DCMAKE_CXX_COMPILER=clang++-20 \
        -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_ONLY="lambda;dynamodb;ssm" \
        -DBUILD_SHARED_LIBS=OFF \
        -DENABLE_UNITY_BUILD=ON \
        -DENABLE_TESTING=OFF \
        -DCMAKE_PREFIX_PATH=/opt/lambda-static \
        -DCMAKE_FIND_LIBRARY_SUFFIXES=.a \
        -DCURL_USE_STATIC_LIBS=ON \
        -DOPENSSL_ROOT_DIR=/opt/lambda-static \
        -DCMAKE_INSTALL_PREFIX=/opt/lambda-install \
    && cmake --build /tmp/aws-sdk-cpp/build --parallel \
    && cmake --install /tmp/aws-sdk-cpp/build \
    && rm -rf /tmp/aws-sdk-cpp

ARG JSON_SHA256=42f6e95cad6ec532fd372391373363b62a14af6d771056dbfc86160e6dfff7aa
RUN dnf install -y xz && dnf clean all \
    && curl -fsSL https://github.com/nlohmann/json/releases/download/v3.12.0/json.tar.xz -o /tmp/json.tar.xz \
    && echo "${JSON_SHA256}  /tmp/json.tar.xz" | sha256sum -c - \
    && mkdir /tmp/json \
    && tar -xf /tmp/json.tar.xz -C /tmp/json --strip-components=1 \
    && cmake -S /tmp/json -B /tmp/json/build -DJSON_BuildTests=OFF -DCMAKE_INSTALL_PREFIX=/opt/lambda-install \
    && cmake --install /tmp/json/build \
    && rm -rf /tmp/json /tmp/json.tar.xz

COPY scripts/build-lambda-in-docker.sh /opt/lambda-builder/build-lambda-in-docker.sh
COPY scripts/mock-lambda-runtime-api.py /opt/lambda-builder/mock-lambda-runtime-api.py
RUN chmod 755 /opt/lambda-builder/build-lambda-in-docker.sh /opt/lambda-builder/mock-lambda-runtime-api.py

WORKDIR /workspace
