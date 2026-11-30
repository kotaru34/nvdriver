// SPDX-License-Identifier: GPL-2.0
// Minimal bounded CUDA regression for explicit and managed memory.
// Run one case per process. A timeout is a hardware-test failure, not a retry signal.
#include <cuda_runtime.h>
#include <cstdio>
#include <cstring>

#define CHECK(call) do { \
    std::fprintf(stderr, "BEGIN %s\n", #call); \
    cudaError_t err = (call); \
    if (err != cudaSuccess) { \
        std::fprintf(stderr, "FAIL %s: %s (%d)\n", #call, cudaGetErrorString(err), int(err)); \
        return 1; \
    } \
    std::fprintf(stderr, "PASS %s\n", #call); \
} while (0)

__global__ void compute(int *data) {
    const int i = threadIdx.x;
    data[i] = data[i] * 2 + 1;
}

int main(int argc, char **argv) {
    if (argc != 2 || (std::strcmp(argv[1], "explicit") && std::strcmp(argv[1], "managed"))) {
        std::fprintf(stderr, "Usage: %s explicit|managed\n", argv[0]);
        return 64;
    }
    const bool managed = std::strcmp(argv[1], "managed") == 0;
    int host[32];
    int *device = nullptr;
    for (int i = 0; i < 32; ++i) host[i] = i;
    CHECK(cudaSetDevice(0));
    if (managed) {
        CHECK(cudaMallocManaged(&device, sizeof(host)));
    } else {
        CHECK(cudaMalloc(&device, sizeof(host)));
    }
    CHECK(cudaMemcpy(device, host, sizeof(host), cudaMemcpyHostToDevice));
    std::fprintf(stderr, "BEGIN compute<<<1,32>>>\n");
    compute<<<1,32>>>(device);
    CHECK(cudaGetLastError());
    CHECK(cudaDeviceSynchronize());
    CHECK(cudaMemcpy(host, device, sizeof(host), cudaMemcpyDeviceToHost));
    for (int i = 0; i < 32; ++i) {
        if (host[i] != i * 2 + 1) {
            std::fprintf(stderr, "FAIL result[%d]=%d expected=%d\n", i, host[i], i * 2 + 1);
            return 2;
        }
    }
    CHECK(cudaFree(device));
    std::fprintf(stderr, "PASS %s SM70 smoke\n", argv[1]);
    return 0;
}
