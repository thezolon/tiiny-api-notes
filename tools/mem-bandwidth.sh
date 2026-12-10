#!/bin/bash
# tools/mem-bandwidth.sh — measure the Tiiny Pocket's SoC memory bandwidth (STREAM).
#
# READ-ONLY w.r.t. device state: it compiles a tiny OpenMP STREAM benchmark into
# /tmp, runs it, and deletes it. It changes nothing persistent. It DOES put the
# memory subsystem under full load for a few seconds (that is the measurement).
# Needs gcc (present on TiinyOS). No sudo. Leaves loaded models alone.
#
# Run on the device:   ssh tiiny 'bash -s' < tools/mem-bandwidth.sh
# or copy it over and:  bash mem-bandwidth.sh
#
# STREAM reports sustainable bandwidth for 4 kernels (Copy/Scale move 2 arrays =
# 16 B/iter; Add/Triad move 3 arrays = 24 B/iter). Triad is the usual headline.
set -e

ARR_MB=${ARR_MB:-512}          # MB per array; 3 arrays => ~1.5 GB working set (>> cache)
NTIMES=${NTIMES:-12}

SRC=$(mktemp /tmp/stream.XXXXXX.c)
BIN=$(mktemp /tmp/stream.XXXXXX)
trap 'rm -f "$SRC" "$BIN"' EXIT

cat > "$SRC" <<'C'
#include <stdio.h>
#include <stdlib.h>
#include <omp.h>
#ifndef N
#define N (64UL*1024*1024)   /* overridden by -DN= at compile time */
#endif
#ifndef NTIMES
#define NTIMES 12
#endif
static double *a,*b,*c;
int main(void){
  size_t bytes=N*sizeof(double);
  a=malloc(bytes); b=malloc(bytes); c=malloc(bytes);
  if(!a||!b||!c){ fprintf(stderr,"alloc failed (%zu MB x3)\n", bytes/1048576); return 1; }
  #pragma omp parallel for
  for(size_t i=0;i<N;i++){ a[i]=1.0; b[i]=2.0; c[i]=0.0; }   /* first-touch */
  double scalar=3.0, t, tc=1e30,ts=1e30,ta=1e30,tt=1e30;
  for(int k=0;k<NTIMES;k++){
    t=omp_get_wtime();
    #pragma omp parallel for
    for(size_t i=0;i<N;i++) c[i]=a[i];
    t=omp_get_wtime()-t; if(t<tc)tc=t;
    t=omp_get_wtime();
    #pragma omp parallel for
    for(size_t i=0;i<N;i++) b[i]=scalar*c[i];
    t=omp_get_wtime()-t; if(t<ts)ts=t;
    t=omp_get_wtime();
    #pragma omp parallel for
    for(size_t i=0;i<N;i++) c[i]=a[i]+b[i];
    t=omp_get_wtime()-t; if(t<ta)ta=t;
    t=omp_get_wtime();
    #pragma omp parallel for
    for(size_t i=0;i<N;i++) a[i]=b[i]+scalar*c[i];
    t=omp_get_wtime()-t; if(t<tt)tt=t;
  }
  double two=2.0*sizeof(double)*N, three=3.0*sizeof(double)*N;
  printf("  threads=%-2d  %.0f MB/array  best-of-%d\n", omp_get_max_threads(), bytes/1048576.0, NTIMES);
  printf("  Copy : %6.1f GB/s\n", two/tc/1e9);
  printf("  Scale: %6.1f GB/s\n", two/ts/1e9);
  printf("  Add  : %6.1f GB/s\n", three/ta/1e9);
  printf("  Triad: %6.1f GB/s   <- headline\n", three/tt/1e9);
  return 0;
}
C

NDOUBLES=$(( ARR_MB*1024*1024/8 ))
echo "Tiiny memory-bandwidth (STREAM)  —  $(date '+%F %T')  —  $(hostname)"
echo "gcc: $(gcc -dumpversion)   cores: $(nproc)   free: $(free -m | awk '/Mem:/{print $7" MB"}')"
gcc -O3 -march=native -fopenmp -DN=${NDOUBLES}UL -DNTIMES=${NTIMES} -o "$BIN" "$SRC" 2>/dev/null \
  || gcc -O3 -fopenmp -DN=${NDOUBLES}UL -DNTIMES=${NTIMES} -o "$BIN" "$SRC"   # fallback if -march=native unsupported

# NOTE: on CIX Sky1 the per-core cpuinfo_max_freq mapping is not stable between
# reads (per-core-binned A720s), so pinning to specific "big" CPU numbers with
# taskset is unreliable. We instead sweep thread counts with the OpenMP runtime
# placing threads (OMP_PLACES=cores) — the all-cores figure is the robust one.
NC=$(nproc)
echo
echo "Thread sweep (OMP_PLACES=cores, best-of-$NTIMES each):"
for th in 1 2 4 6 8 $NC; do
  [ "$th" -gt "$NC" ] && continue
  printf '  -- %s threads --\n' "$th"
  OMP_NUM_THREADS=$th OMP_PROC_BIND=spread OMP_PLACES=cores "$BIN" | sed 's/^/  /'
done
echo
echo "Headline = the Triad GB/s at the highest thread count (where the memory"
echo "controller saturates). Nothing persistent was changed on the device."
