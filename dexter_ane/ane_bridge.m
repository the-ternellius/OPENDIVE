// A tiny Core ML bridge for Python ctypes: load a compiled model (.mlmodelc) and run it on fp16 input, without
// holding the Python GIL (ctypes.CDLL releases it around every call). coremltools' MLModel.predict keeps the GIL
// for the whole prediction, which stalls every other Python thread (and so MLX dispatch) for ~75 ms.
//
// build: clang -O2 -fobjc-arc -dynamiclib -framework Foundation -framework CoreML ane_bridge.m -o libane_bridge.dylib

#import <CoreML/CoreML.h>
#import <Foundation/Foundation.h>
#include <string.h>

// units: 0 = CPU only, 1 = CPU+GPU, 2 = all, 3 = CPU+Neural Engine
void *ane_load(const char *path, int units, char *error, int error_size) {
  @autoreleasepool {
    MLModelConfiguration *config = [[MLModelConfiguration alloc] init];
    MLComputeUnits table[] = {MLComputeUnitsCPUOnly, MLComputeUnitsCPUAndGPU, MLComputeUnitsAll,
                              MLComputeUnitsCPUAndNeuralEngine};
    config.computeUnits = table[units];
    NSError *err = nil;
    NSURL *url = [NSURL fileURLWithPath:[NSString stringWithUTF8String:path]];
    MLModel *model = [MLModel modelWithContentsOfURL:url configuration:config error:&err];
    if (model == nil) {
      snprintf(error, error_size, "%s", err.localizedDescription.UTF8String);
      return NULL;
    }
    return (__bridge_retained void *)model;
  }
}

void ane_free(void *handle) {
  if (handle) {
    MLModel *model = (__bridge_transfer MLModel *)handle;
    model = nil;
  }
}

// input: a C-contiguous fp16 matrix rows x cols; output: a C-contiguous fp16 matrix out_rows x out_cols.
int ane_predict(void *handle, const char *in_name, void *input, long rows, long cols, const char *out_name,
                void *output, long out_rows, long out_cols, char *error, int error_size) {
  @autoreleasepool {
    MLModel *model = (__bridge MLModel *)handle;
    NSError *err = nil;
    MLMultiArray *x = [[MLMultiArray alloc] initWithDataPointer:input
                                                          shape:@[ @(rows), @(cols) ]
                                                       dataType:MLMultiArrayDataTypeFloat16
                                                        strides:@[ @(cols), @1 ]
                                                    deallocator:nil
                                                          error:&err];
    if (x == nil) {
      snprintf(error, error_size, "input: %s", err.localizedDescription.UTF8String);
      return 1;
    }
    NSString *name = [NSString stringWithUTF8String:in_name];
    MLDictionaryFeatureProvider *features =
        [[MLDictionaryFeatureProvider alloc] initWithDictionary:@{name : x} error:&err];
    id<MLFeatureProvider> result = [model predictionFromFeatures:features error:&err];
    if (result == nil) {
      snprintf(error, error_size, "predict: %s", err.localizedDescription.UTF8String);
      return 2;
    }
    MLMultiArray *y = [result featureValueForName:[NSString stringWithUTF8String:out_name]].multiArrayValue;
    if (y == nil || y.dataType != MLMultiArrayDataTypeFloat16 || y.shape.count != 2 ||
        y.shape[0].longValue != out_rows || y.shape[1].longValue != out_cols) {
      snprintf(error, error_size, "unexpected output %s", y.description.UTF8String);
      return 3;
    }
    long row_stride = y.strides[0].longValue, col_stride = y.strides[1].longValue;
    __block int status = 0;
    [y getBytesWithHandler:^(const void *bytes, NSInteger size) {
      const uint16_t *src = (const uint16_t *)bytes;
      uint16_t *dst = (uint16_t *)output;
      if (col_stride == 1 && row_stride == out_cols) {
        memcpy(dst, src, out_rows * out_cols * sizeof(uint16_t));
      } else if (col_stride == 1) {
        for (long r = 0; r < out_rows; r++) memcpy(dst + r * out_cols, src + r * row_stride, out_cols * 2);
      } else {
        for (long r = 0; r < out_rows; r++)
          for (long c = 0; c < out_cols; c++) dst[r * out_cols + c] = src[r * row_stride + c * col_stride];
      }
    }];
    return status;
  }
}
