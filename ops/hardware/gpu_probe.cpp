// One card at a time, plainly: is its memory good, and how fast is the way to it.
//
//   gpu-probe [MiB of memory to test per card, default 1024; 0 = all that is free but 512]
//
// For every card the runtime shows (pick them with ROCR_VISIBLE_DEVICES or
// CUDA_VISIBLE_DEVICES): its PCI address, the copy rate host -> card -> host
// with pinned memory, and a pattern written to its memory and read back. One
// JSON object per card; exit 1 when a card failed, 3 when there is none. The
// same source is built against HIP (MAG_HIP) and CUDA; it has no kernels.
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#ifdef MAG_HIP
#include <hip/hip_runtime.h>
#define API(name) hip##name
using Error = hipError_t;
static const Error kOk = hipSuccess;
static Error pinned(void **p, size_t n) { return hipHostMalloc(p, n, 0); }
static void unpin(void *p) { (void)hipHostFree(p); }
#else
#include <cuda_runtime_api.h>
#define API(name) cuda##name
using Error = cudaError_t;
static const Error kOk = cudaSuccess;
static Error pinned(void **p, size_t n) { return cudaHostAlloc(p, n, 0); }
static void unpin(void *p) { cudaFreeHost(p); }
#endif

static double seconds() {
  return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
}
static uint64_t mix(uint64_t x) {  // splitmix64: every address its own value
  x += 0x9e3779b97f4a7c15ull;
  x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ull;
  x = (x ^ (x >> 27)) * 0x94d049bb133111ebull;
  return x ^ (x >> 31);
}

struct Result {
  double up = 0, down = 0;
  size_t tested = 0, wrong = 0;
  const char *error = nullptr;
};

static Result probe(size_t want) {
  Result r;
  const size_t block = 256ull << 20;
  size_t free = 0, total = 0;
  Error e = API(MemGetInfo)(&free, &total);
  if (e != kOk) { r.error = API(GetErrorString)(e); return r; }
  const size_t spare = 512ull << 20;
  if (want == 0) want = free > spare ? free - spare : 0;
  want = want / block * block;
  if (want < block || want > free) { r.error = "not enough free memory on the card"; return r; }
  uint64_t *host = nullptr, *back = nullptr;
  char *card = nullptr;
  if ((e = pinned((void **)&host, block)) == kOk && (e = pinned((void **)&back, block)) == kOk)
    e = API(Malloc)((void **)&card, want);
  const size_t words = block / 8;
  double up = 0, down = 0;
  // All of it is written first and read afterwards: an address that is not
  // wired shows up as another address' pattern.
  for (size_t at = 0; e == kOk && at < want; at += block) {
    for (size_t i = 0; i < words; ++i) host[i] = mix(at / 8 + i);
    const double t = seconds();
    e = API(Memcpy)(card + at, host, block, API(MemcpyHostToDevice));
    up += seconds() - t;
  }
  for (size_t at = 0; e == kOk && at < want; at += block) {
    const double t = seconds();
    e = API(Memcpy)(back, card + at, block, API(MemcpyDeviceToHost));
    down += seconds() - t;
    for (size_t i = 0; e == kOk && i < words; ++i) r.wrong += back[i] != mix(at / 8 + i);
    if (e == kOk) r.tested += block;
  }
  if (e != kOk) r.error = API(GetErrorString)(e);
  else { r.up = want / up / 1e9; r.down = want / down / 1e9; }
  if (card) (void)API(Free)(card);
  if (host) unpin(host);
  if (back) unpin(back);
  return r;
}

int main(int argc, char **argv) {
#ifdef MAG_HIP
  (void)hipInit(0);
#endif
  const size_t want = (argc > 1 ? strtoull(argv[1], nullptr, 10) : 1024) << 20;
  int n = 0;
  if (API(GetDeviceCount)(&n) != kOk || n < 1) {
    fprintf(stderr, "gpu-probe: no card\n");
    return 3;
  }
  bool bad = false;
  for (int i = 0; i < n; ++i) {
    char pci[32] = "";
    if (API(DeviceGetPCIBusId)(pci, sizeof pci, i) != kOk || API(SetDevice)(i) != kOk) {
      fprintf(stderr, "gpu-probe: device selection failed at ordinal %d\n", i);
      return 3;
    }
    const Result r = probe(want);
    const bool ok = !r.error && r.wrong == 0 && r.tested > 0;
    bad = bad || !ok;
    printf("{\"device\":%d,\"pci\":\"%s\",\"ok\":%s,\"tested_mib\":%zu,\"wrong_words\":%zu,\"to_card_gb_s\":%.2f,\"from_card_gb_s\":%.2f,\"error\":\"%s\"}\n",
           i, pci, ok ? "true" : "false", r.tested >> 20, r.wrong, r.up, r.down, r.error ? r.error : "");
    fflush(stdout);
  }
  return bad ? 1 : 0;
}
