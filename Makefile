# Builds the solver engine as a shared library next to the Python package.
# OpenMP speeds up the lookahead; set OPENMP= to build without it (the default on macOS).
CC ?= cc
UNAME := $(shell uname -s)
ifeq ($(UNAME),Darwin)
  OPENMP ?=
  SO := blockblast/_engine.dylib
else
  OPENMP ?= -fopenmp
  SO := blockblast/_engine.so
endif
CFLAGS ?= -O3 -march=native

EMCC ?= emcc

all: $(SO)

$(SO): engine/blockblast.c
	$(CC) $(CFLAGS) $(OPENMP) -shared -fPIC -o $@ $< -lm

wasm: engine/blockblast.c
	mkdir -p docs/wasm
	$(EMCC) -O3 $< -o docs/wasm/blockblast.mjs \
		-sMODULARIZE=1 -sEXPORT_ES6=1 -sENVIRONMENT='web,worker,node' \
		-sALLOW_MEMORY_GROWTH=1 -sINITIAL_MEMORY=33554432 -sSTACK_SIZE=4194304 \
		-sEXPORTED_RUNTIME_METHODS='["HEAPF32","HEAPF64","HEAP32","HEAPU32","stringToNewUTF8"]' \
		-sEXPORTED_FUNCTIONS='["_malloc","_free","_bb_wasm_init","_bb_wasm_set_weights_f32","_bb_wasm_set_weights_f64","_bb_wasm_set_param","_bb_wasm_r15_active","_bb_wasm_r18_active","_bb_wasm_weight","_bb_wasm_veto_last","_bb_wasm_veto2_last","_bb_wasm_solve"]' \
		-lm

test: all
	python3 -m unittest discover -s tests -v

clean:
	rm -f blockblast/_engine.so blockblast/_engine.dylib

.PHONY: all wasm test clean
