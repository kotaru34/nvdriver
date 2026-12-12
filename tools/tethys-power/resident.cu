#include <cuda_runtime.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#define C(x) do { auto e = (x); if (e != cudaSuccess) { \
    fprintf(stderr, "%s: %s\n", #x, cudaGetErrorString(e)); exit(1); } } while (0)

__global__ void compute(const int* in, int* out) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    out[i] = in[i] * 2 + 1;
}

int main() {
    constexpr int N = 1 << 20;
    constexpr size_t B = N * sizeof(int);
    int *h, *mapped, *out, *d;
    cudaStream_t s;
    cudaGraph_t graph;
    cudaGraphExec_t exec;
    C(cudaHostAlloc(&h, B, cudaHostAllocMapped));
    C(cudaHostGetDevicePointer(&mapped, h, 0));
    C(cudaMallocHost(&out, B));
    C(cudaMalloc(&d, B));
    C(cudaStreamCreate(&s));
    C(cudaStreamBeginCapture(s, cudaStreamCaptureModeGlobal));
    compute<<<N/256, 256, 0, s>>>(mapped, d);
    C(cudaMemcpyAsync(out, d, B, cudaMemcpyDeviceToHost, s));
    C(cudaStreamEndCapture(s, &graph));
    C(cudaGraphInstantiate(&exec, graph, 0));
    auto step = [&](int round) {
        for (int i = 0; i < N; ++i) h[i] = i + round;
        C(cudaGraphLaunch(exec, s));
        C(cudaStreamSynchronize(s));
        for (int i = 0; i < N; ++i) {
            if (out[i] != (i + round) * 2 + 1) exit(2);
        }
    };
    step(0);
    puts("READY"); fflush(stdout);
    char cmd[64];
    int round = 0;
    while (fgets(cmd, sizeof(cmd), stdin)) {
        if (strcmp(cmd, "STOP\n") == 0) break;
        if (strcmp(cmd, "RUN\n") != 0) return 3;
        step(++round);
        puts("PASS"); fflush(stdout);
    }
    C(cudaGraphExecDestroy(exec));
    C(cudaGraphDestroy(graph));
    C(cudaStreamDestroy(s));
    C(cudaFree(d));
    C(cudaFreeHost(h));
    C(cudaFreeHost(out));
    return 0;
}
