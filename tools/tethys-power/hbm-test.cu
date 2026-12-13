// Standalone HBM integrity/bandwidth test, no resident inference state.
#include <cuda_runtime.h>
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <algorithm>
#define C(x) do { cudaError_t e=(x); if(e!=cudaSuccess){ \
    fprintf(stderr,"%s: %s\n",#x,cudaGetErrorString(e)); return 1; } } while(0)
__host__ __device__ uint64_t pattern(uint64_t i, int pass) {
    if (pass==0) return 0;
    if (pass==1) return ~uint64_t(0);
    if (pass==2) return 0xaaaaaaaaaaaaaaaaULL;
    if (pass==3) return 0x5555555555555555ULL;
    uint64_t x=i+0x9e3779b97f4a7c15ULL;
    x=(x^(x>>30))*0xbf58476d1ce4e5b9ULL;
    x=(x^(x>>27))*0x94d049bb133111ebULL;
    x^=x>>31;
    return pass==4?x:~x;
}
__global__ void fill(uint64_t* a, size_t n, int pass, uint64_t offset) {
    for(size_t i=blockIdx.x*size_t(blockDim.x)+threadIdx.x;i<n;i+=gridDim.x*size_t(blockDim.x))
        a[i]=pattern(i+offset,pass);
}
__global__ void verify(const uint64_t* a,size_t n,int pass,uint64_t offset,unsigned long long* bad) {
    unsigned long long local=0;
    for(size_t i=blockIdx.x*size_t(blockDim.x)+threadIdx.x;i<n;i+=gridDim.x*size_t(blockDim.x))
        local+=(a[i]!=pattern(i+offset,pass));
    if(local) atomicAdd(bad,local);
}
__global__ void copy_mem(const uint64_t* a,uint64_t* b,size_t n) {
    for(size_t i=blockIdx.x*size_t(blockDim.x)+threadIdx.x;i<n;i+=gridDim.x*size_t(blockDim.x))
        b[i]=a[i];
}
int main() {
    size_t free,total;
    C(cudaMemGetInfo(&free,&total));
    // Two separate buffers, 85% of currently free VRAM combined.
    size_t n=(free/100*85/2/sizeof(uint64_t))/256*256;
    size_t bytes=n*sizeof(uint64_t);
    if(bytes<4ULL*1024*1024*1024) { fprintf(stderr,"Not enough free VRAM\n");return 2; }
    uint64_t *a,*b;
    unsigned long long *bad,errors=0;
    C(cudaMalloc(&a,bytes)); C(cudaMalloc(&b,bytes)); C(cudaMalloc(&bad,sizeof(*bad)));
    C(cudaMemset(bad,0,sizeof(*bad)));
    for(int pass=0;pass<6;pass++){
        fill<<<2048,256>>>(a,n,pass,0);
        fill<<<2048,256>>>(b,n,pass,n);
        C(cudaGetLastError()); C(cudaDeviceSynchronize());
        verify<<<2048,256>>>(a,n,pass,0,bad);
        verify<<<2048,256>>>(b,n,pass,n,bad);
        C(cudaGetLastError()); C(cudaDeviceSynchronize());
        C(cudaMemcpy(&errors,bad,sizeof(errors),cudaMemcpyDeviceToHost));
        if(errors){fprintf(stderr,"Pattern %d: %llu mismatches\n",pass,errors);return 3;}
        // Independent CPU verification of distributed device locations.
        for(int j=0;j<128;j++){
            size_t i=(uint64_t(j)*0x9e3779b97f4a7c15ULL)%n;
            uint64_t x,y;
            C(cudaMemcpy(&x,a+i,sizeof(x),cudaMemcpyDeviceToHost));
            C(cudaMemcpy(&y,b+i,sizeof(y),cudaMemcpyDeviceToHost));
            if(x!=pattern(i,pass)||y!=pattern(i+n,pass)){
                fprintf(stderr,"CPU readback mismatch, pattern %d\n",pass);return 4;
            }
        }
    }
    // Read + write bandwidth, measured on allocations much larger than L2.
    cudaEvent_t start,end;
    C(cudaEventCreate(&start)); C(cudaEventCreate(&end));
    C(cudaEventRecord(start));
    for(int i=0;i<32;i++)copy_mem<<<2048,256>>>(a,b,n);
    C(cudaGetLastError()); C(cudaEventRecord(end)); C(cudaEventSynchronize(end));
    float ms=0; C(cudaEventElapsedTime(&ms,start,end));
    verify<<<2048,256>>>(b,n,5,0,bad);
    C(cudaGetLastError()); C(cudaDeviceSynchronize());
    C(cudaMemcpy(&errors,bad,sizeof(errors),cudaMemcpyDeviceToHost));
    if(errors||ms<=0){fprintf(stderr,"Copy verification failed: %llu\n",errors);return 5;}
    C(cudaEventDestroy(start)); C(cudaEventDestroy(end));
    C(cudaFree(bad)); C(cudaFree(b)); C(cudaFree(a));
    printf("{\"tested_gib\":%.3f,\"patterns\":6,\"mismatches\":0,\"copy_gb_s\":%.3f}\n",
           2.0*bytes/1073741824.0,2.0*bytes*32/(ms*1e6));
    return 0;
}
