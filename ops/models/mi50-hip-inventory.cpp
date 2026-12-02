// Map actual visible HIP devices to PCI BDFs. No allocations or writes.
#include <hip/hip_runtime.h>
#include <cstdio>
#include <cstring>
int main() {
    int count = 0;
    if (hipGetDeviceCount(&count) != hipSuccess) return 2;
    for (int i = 0; i < count; ++i) {
        char bdf[32]{};
        hipDeviceProp_t prop{};
        if (hipDeviceGetPCIBusId(bdf, sizeof(bdf), i) != hipSuccess ||
            hipGetDeviceProperties(&prop, i) != hipSuccess) return 2;
        std::printf("%d %s %s\n", i, bdf, prop.gcnArchName);
    }
    return 0;
}
