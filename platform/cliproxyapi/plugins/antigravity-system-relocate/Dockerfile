# Tests and builds the plugin on its node (roles/cliproxyapi), for the node's architecture and the
# glibc of the CLIProxyAPI image (Debian bookworm): docker build --output type=local,dest=<dir> .
FROM golang:1.26.11-bookworm@sha256:ea47ee45f1284d60f9cc09cb2c3bb4f508c256b640bd8bb30342ff13d1adcb52 AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY *.go ./
RUN go vet ./... && go test ./... \
 && go build -trimpath -buildmode=c-shared -ldflags=-s -o /out/antigravity-system-relocate.so .

FROM scratch
COPY --from=build /out/antigravity-system-relocate.so /
