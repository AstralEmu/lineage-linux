// SPDX-License-Identifier: MPL-2.0
// Android side of the L2 probe. Wraps a dma-buf sent by the chroot as an
// AHardwareBuffer, either directly (AHardwareBuffer_createFromHandle) or, when
// gralloc refuses the foreign handle, by importing it into the Adreno Vulkan
// driver and copying it into a gralloc buffer. The Java layer puts the resulting
// AHardwareBuffer on a SurfaceFlinger layer with Transaction.setBuffer.
//
// It also starts the chroot producer in a private mount namespace.
#define _GNU_SOURCE
#include <android/hardware_buffer.h>
#include <cutils/native_handle.h>
#include <fcntl.h>
#include <linux/dma-heap.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <jni.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>
#include <vulkan/vulkan.h>

#include "chroot-exec.h"

#define FORMAT VK_FORMAT_R8G8B8A8_UNORM
#define BPP 4u

// vndk/hardware_buffer.h, values from GraphicBuffer::HandleWrapMethod.
enum {
    L2_CREATE_FROM_HANDLE_REGISTER = 2,
    L2_CREATE_FROM_HANDLE_CLONE = 3,
};
extern int AHardwareBuffer_createFromHandle(const AHardwareBuffer_Desc *desc,
                                            const native_handle_t *handle, int32_t method,
                                            AHardwareBuffer **out_buffer);
extern const native_handle_t *AHardwareBuffer_getNativeHandle(const AHardwareBuffer *buffer);

#define AHB_USAGE_DISPLAY                                                     \
    (AHARDWAREBUFFER_USAGE_GPU_SAMPLED_IMAGE | AHARDWAREBUFFER_USAGE_GPU_COLOR_OUTPUT | \
     AHARDWAREBUFFER_USAGE_COMPOSER_OVERLAY)

struct gpu_state {
    VkInstance instance;
    VkPhysicalDevice physical;
    VkDevice device;
    VkQueue queue;
    uint32_t queue_family;
    int has_dma_buf;
    int has_external_fd;
    int has_android_buffer;
    char driver[256];
    char extensions[4096];
};

static struct gpu_state *gpu;
static PFN_vkGetMemoryFdPropertiesKHR get_memory_fd_properties;
static PFN_vkGetAndroidHardwareBufferPropertiesANDROID get_android_buffer_properties;

static void fail(const char *what) {
    fprintf(stderr, "probe: error: %s\n", what);
}

static void throw_illegal(JNIEnv *env, const char *what) {
    fail(what);
    jclass cls = (*env)->FindClass(env, "java/lang/IllegalStateException");
    if (cls != NULL) (*env)->ThrowNew(env, cls, what);
}

static int has_extension(const VkExtensionProperties *list, uint32_t count, const char *name) {
    for (uint32_t i = 0; i < count; i++)
        if (strcmp(list[i].extensionName, name) == 0) return 1;
    return 0;
}

static int gpu_init(void) {
    if (gpu != NULL) return 0;
    gpu = calloc(1, sizeof(*gpu));
    if (gpu == NULL) return -1;
    VkApplicationInfo app = {
        .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
        .apiVersion = VK_API_VERSION_1_1,
    };
    VkInstanceCreateInfo instance_info = {
        .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
        .pApplicationInfo = &app,
    };
    if (vkCreateInstance(&instance_info, NULL, &gpu->instance) != VK_SUCCESS) return -1;

    uint32_t count = 8;
    VkPhysicalDevice devices[8];
    VkResult result = vkEnumeratePhysicalDevices(gpu->instance, &count, devices);
    if (result != VK_SUCCESS && result != VK_INCOMPLETE) return -1;
    for (uint32_t i = 0; i < count; i++) {
        uint32_t families = 16;
        VkQueueFamilyProperties family_info[16];
        vkGetPhysicalDeviceQueueFamilyProperties(devices[i], &families, family_info);
        for (uint32_t f = 0; f < families; f++) {
            if (family_info[f].queueFlags & (VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_TRANSFER_BIT)) {
                gpu->physical = devices[i];
                gpu->queue_family = f;
                break;
            }
        }
        if (gpu->physical != VK_NULL_HANDLE) break;
    }
    if (gpu->physical == VK_NULL_HANDLE) return -1;

    VkPhysicalDeviceProperties properties;
    vkGetPhysicalDeviceProperties(gpu->physical, &properties);
    snprintf(gpu->driver, sizeof(gpu->driver), "%s", properties.deviceName);

    uint32_t extension_count = 0;
    if (vkEnumerateDeviceExtensionProperties(gpu->physical, NULL, &extension_count, NULL) != VK_SUCCESS)
        return -1;
    VkExtensionProperties *extensions =
        calloc(extension_count ? extension_count : 1, sizeof(*extensions));
    if (extensions == NULL) return -1;
    if (vkEnumerateDeviceExtensionProperties(gpu->physical, NULL, &extension_count, extensions) !=
        VK_SUCCESS) {
        free(extensions);
        return -1;
    }
    gpu->has_dma_buf = has_extension(extensions, extension_count,
                                     VK_EXT_EXTERNAL_MEMORY_DMA_BUF_EXTENSION_NAME);
    gpu->has_external_fd =
        has_extension(extensions, extension_count, VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME);
    gpu->has_android_buffer =
        has_extension(extensions, extension_count,
                      VK_ANDROID_EXTERNAL_MEMORY_ANDROID_HARDWARE_BUFFER_EXTENSION_NAME);
    size_t used = 0;
    for (uint32_t i = 0; i < extension_count && used < sizeof(gpu->extensions); i++) {
        int written = snprintf(gpu->extensions + used, sizeof(gpu->extensions) - used, "%s%s",
                               used ? " " : "", extensions[i].extensionName);
        if (written < 0) break;
        used += (size_t)written;
    }
    free(extensions);

    const char *wanted[3] = {
        VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME,
        VK_EXT_EXTERNAL_MEMORY_DMA_BUF_EXTENSION_NAME,
        VK_ANDROID_EXTERNAL_MEMORY_ANDROID_HARDWARE_BUFFER_EXTENSION_NAME,
    };
    const char *enabled[3];
    uint32_t enabled_count = 0;
    if (gpu->has_external_fd) enabled[enabled_count++] = wanted[0];
    if (gpu->has_dma_buf) enabled[enabled_count++] = wanted[1];
    if (gpu->has_android_buffer) enabled[enabled_count++] = wanted[2];

    float priority = 1.0f;
    VkDeviceQueueCreateInfo queue_info = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueFamilyIndex = gpu->queue_family,
        .queueCount = 1,
        .pQueuePriorities = &priority,
    };
    VkDeviceCreateInfo device_info = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .queueCreateInfoCount = 1,
        .pQueueCreateInfos = &queue_info,
        .enabledExtensionCount = enabled_count,
        .ppEnabledExtensionNames = enabled,
    };
    if (vkCreateDevice(gpu->physical, &device_info, NULL, &gpu->device) != VK_SUCCESS) return -1;
    vkGetDeviceQueue(gpu->device, gpu->queue_family, 0, &gpu->queue);
    if (gpu->has_external_fd) {
        get_memory_fd_properties = (PFN_vkGetMemoryFdPropertiesKHR)vkGetDeviceProcAddr(
            gpu->device, "vkGetMemoryFdPropertiesKHR");
        if (get_memory_fd_properties == NULL) return -1;
    }
    if (gpu->has_android_buffer) {
        get_android_buffer_properties = (PFN_vkGetAndroidHardwareBufferPropertiesANDROID)
            vkGetDeviceProcAddr(gpu->device, "vkGetAndroidHardwareBufferPropertiesANDROID");
        if (get_android_buffer_properties == NULL) return -1;
    }
    return 0;
}

static uint32_t memory_type(uint32_t bits, VkMemoryPropertyFlags wanted) {
    VkPhysicalDeviceMemoryProperties properties;
    vkGetPhysicalDeviceMemoryProperties(gpu->physical, &properties);
    for (uint32_t i = 0; i < properties.memoryTypeCount; i++) {
        if ((bits & (1u << i)) == 0) continue;
        if ((properties.memoryTypes[i].propertyFlags & wanted) == wanted) return i;
    }
    return UINT32_MAX;
}

static void submit_and_wait(VkCommandBuffer command) {
    vkEndCommandBuffer(command);
    VkFenceCreateInfo fence_info = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    VkFence fence;
    if (vkCreateFence(gpu->device, &fence_info, NULL, &fence) != VK_SUCCESS) return;
    VkSubmitInfo submit = {
        .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
        .commandBufferCount = 1,
        .pCommandBuffers = &command,
    };
    vkQueueSubmit(gpu->queue, 1, &submit, fence);
    vkWaitForFences(gpu->device, 1, &fence, VK_TRUE, 5000000000ull);
    vkDestroyFence(gpu->device, fence, NULL);
}

static VkCommandBuffer begin_commands(VkCommandPool pool) {
    VkCommandBufferAllocateInfo allocate = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = pool,
        .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY,
        .commandBufferCount = 1,
    };
    VkCommandBuffer command;
    vkAllocateCommandBuffers(gpu->device, &allocate, &command);
    VkCommandBufferBeginInfo begin = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    vkBeginCommandBuffer(command, &begin);
    return command;
}

// Import the dma-buf as a linear sampled image and copy it into the Android
// buffer's Vulkan image. Returns 0 on success.
static int import_and_copy(int fd, uint32_t width, uint32_t height, uint32_t stride_px,
                           AHardwareBuffer *target_buffer) {
    VkExternalMemoryImageCreateInfo external_source = {
        .sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO,
        .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT,
    };
    VkImageCreateInfo source_info = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
        .pNext = &external_source,
        .imageType = VK_IMAGE_TYPE_2D,
        .format = FORMAT,
        .extent = {width, height, 1},
        .mipLevels = 1,
        .arrayLayers = 1,
        .samples = VK_SAMPLE_COUNT_1_BIT,
        .tiling = VK_IMAGE_TILING_LINEAR,
        .usage = VK_IMAGE_USAGE_TRANSFER_SRC_BIT,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED,
    };
    VkImage source;
    if (vkCreateImage(gpu->device, &source_info, NULL, &source) != VK_SUCCESS) return -1;
    VkImageSubresource subresource = {.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT};
    VkSubresourceLayout layout;
    vkGetImageSubresourceLayout(gpu->device, source, &subresource, &layout);
    if (layout.rowPitch != (uint64_t)stride_px * BPP) {
        fprintf(stderr, "probe: error: driver linear row pitch %llu is not the dma-buf stride %u\n",
                (unsigned long long)layout.rowPitch, stride_px * BPP);
        return -1;
    }
    VkMemoryRequirements source_requirements;
    vkGetImageMemoryRequirements(gpu->device, source, &source_requirements);
    VkMemoryFdPropertiesKHR fd_properties = {.sType = VK_STRUCTURE_TYPE_MEMORY_FD_PROPERTIES_KHR};
    if (get_memory_fd_properties(gpu->device, VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT, fd,
                                 &fd_properties) != VK_SUCCESS) {
        fail("vkGetMemoryFdPropertiesKHR failed on the dma-buf");
        return -1;
    }
    uint32_t source_bits = source_requirements.memoryTypeBits & fd_properties.memoryTypeBits;
    uint32_t source_type = memory_type(source_bits, 0);
    if (source_type == UINT32_MAX) {
        fail("no common memory type for the dma-buf");
        return -1;
    }
    VkMemoryDedicatedAllocateInfo source_dedicated = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO,
        .image = source,
    };
    VkImportMemoryFdInfoKHR import_info = {
        .sType = VK_STRUCTURE_TYPE_IMPORT_MEMORY_FD_INFO_KHR,
        .pNext = &source_dedicated,
        .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT,
        .fd = fd,
    };
    VkMemoryAllocateInfo source_allocate = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .pNext = &import_info,
        .allocationSize = source_requirements.size,
        .memoryTypeIndex = source_type,
    };
    VkDeviceMemory source_memory;
    if (vkAllocateMemory(gpu->device, &source_allocate, NULL, &source_memory) != VK_SUCCESS) {
        fail("vkAllocateMemory failed for the imported dma-buf");
        return -1;
    }
    if (vkBindImageMemory(gpu->device, source, source_memory, 0) != VK_SUCCESS) return -1;

    VkAndroidHardwareBufferFormatPropertiesANDROID format_properties = {
        .sType = VK_STRUCTURE_TYPE_ANDROID_HARDWARE_BUFFER_FORMAT_PROPERTIES_ANDROID,
    };
    VkAndroidHardwareBufferPropertiesANDROID buffer_properties = {
        .sType = VK_STRUCTURE_TYPE_ANDROID_HARDWARE_BUFFER_PROPERTIES_ANDROID,
        .pNext = &format_properties,
    };
    if (get_android_buffer_properties(gpu->device, target_buffer, &buffer_properties) !=
        VK_SUCCESS) {
        fail("vkGetAndroidHardwareBufferPropertiesANDROID failed");
        return -1;
    }
    VkExternalMemoryImageCreateInfo external_target = {
        .sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO,
        .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_ANDROID_HARDWARE_BUFFER_BIT_ANDROID,
    };
    VkImageCreateInfo target_info = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
        .pNext = &external_target,
        .imageType = VK_IMAGE_TYPE_2D,
        .format = FORMAT,
        .extent = {width, height, 1},
        .mipLevels = 1,
        .arrayLayers = 1,
        .samples = VK_SAMPLE_COUNT_1_BIT,
        .tiling = VK_IMAGE_TILING_OPTIMAL,
        .usage = VK_IMAGE_USAGE_TRANSFER_DST_BIT,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED,
    };
    VkImage target;
    if (vkCreateImage(gpu->device, &target_info, NULL, &target) != VK_SUCCESS) return -1;
    VkMemoryRequirements target_requirements;
    vkGetImageMemoryRequirements(gpu->device, target, &target_requirements);
    uint32_t target_type = memory_type(target_requirements.memoryTypeBits & buffer_properties.memoryTypeBits, 0);
    if (target_type == UINT32_MAX) {
        fail("no common memory type for the Android buffer");
        return -1;
    }
    VkMemoryDedicatedAllocateInfo target_dedicated = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO,
        .image = target,
    };
    VkImportAndroidHardwareBufferInfoANDROID import_buffer = {
        .sType = VK_STRUCTURE_TYPE_IMPORT_ANDROID_HARDWARE_BUFFER_INFO_ANDROID,
        .pNext = &target_dedicated,
        .buffer = target_buffer,
    };
    VkMemoryAllocateInfo target_allocate = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .pNext = &import_buffer,
        .allocationSize = target_requirements.size,
        .memoryTypeIndex = target_type,
    };
    VkDeviceMemory target_memory;
    if (vkAllocateMemory(gpu->device, &target_allocate, NULL, &target_memory) != VK_SUCCESS) {
        fail("vkAllocateMemory failed for the Android buffer");
        return -1;
    }
    if (vkBindImageMemory(gpu->device, target, target_memory, 0) != VK_SUCCESS) return -1;

    VkCommandPoolCreateInfo pool_info = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
        .queueFamilyIndex = gpu->queue_family,
    };
    VkCommandPool pool;
    if (vkCreateCommandPool(gpu->device, &pool_info, NULL, &pool) != VK_SUCCESS) return -1;
    VkCommandBuffer command = begin_commands(pool);

    VkImageMemoryBarrier to_source = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_MEMORY_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT,
        .oldLayout = VK_IMAGE_LAYOUT_UNDEFINED,
        .newLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
        .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .image = source,
        .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1},
    };
    VkImageMemoryBarrier to_target = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
        .srcAccessMask = 0,
        .dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
        .oldLayout = VK_IMAGE_LAYOUT_UNDEFINED,
        .newLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
        .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .image = target,
        .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1},
    };
    vkCmdPipelineBarrier(command, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                         0, 0, NULL, 0, NULL, 1, &to_source);
    vkCmdPipelineBarrier(command, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                         0, 0, NULL, 0, NULL, 1, &to_target);
    VkImageCopy region = {
        .srcSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
        .dstSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
        .extent = {width, height, 1},
    };
    vkCmdCopyImage(command, source, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, target,
                   VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region);
    VkMemoryBarrier host = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_HOST_READ_BIT | VK_ACCESS_MEMORY_READ_BIT,
    };
    vkCmdPipelineBarrier(command, VK_PIPELINE_STAGE_TRANSFER_BIT,
                         VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0, 1, &host, 0, NULL, 0, NULL);
    submit_and_wait(command);
    vkDestroyCommandPool(gpu->device, pool, NULL);
    return 0;
}

// Android 17's android.hardware.HardwareBuffer keeps a GraphicBufferWrapper in
// its native field: one sp<GraphicBuffer>. HardwareBuffer.create() builds that
// object in Java. A dma-buf imported with AHardwareBuffer_createFromHandle has no
// Java object, so it is given a wrapper of the same single-pointer shape; the
// Java HardwareBuffer owns it, and its finalizer deletes the wrapper and drops
// the reference AHardwareBuffer_createFromHandle took.
static AHardwareBuffer *as_buffer(jlong wrapper) {
    return (AHardwareBuffer *)(*(void **)(intptr_t)wrapper);
}

static jlong wrapper_for(AHardwareBuffer *buffer) {
    void **wrapper = malloc(sizeof(void *));
    if (wrapper == NULL) return 0;
    *wrapper = buffer;
    return (jlong)(intptr_t)wrapper;
}

JNIEXPORT jint JNICALL Java_L2Probe_nativeBufferFd(JNIEnv *env, jclass cls, jlong wrapper) {
    (void)env;
    (void)cls;
    const native_handle_t *handle = AHardwareBuffer_getNativeHandle(as_buffer(wrapper));
    if (handle == NULL || handle->numFds < 1) return -1;
    return dup(handle->data[0]);
}

JNIEXPORT jint JNICALL Java_L2Probe_nativeBufferStride(JNIEnv *env, jclass cls, jlong wrapper) {
    (void)env;
    (void)cls;
    AHardwareBuffer_Desc desc;
    AHardwareBuffer_describe(as_buffer(wrapper), &desc);
    return (jint)desc.stride;
}

JNIEXPORT jstring JNICALL Java_L2Probe_nativeExtensions(JNIEnv *env, jclass cls) {
    (void)cls;
    if (gpu_init() != 0) {
        throw_illegal(env, "cannot create a Vulkan device");
        return NULL;
    }
    char report[8192];
    snprintf(report, sizeof(report),
             "driver=%s dma_buf=%d external_fd=%d android_buffer=%d extensions=%s", gpu->driver,
             gpu->has_dma_buf, gpu->has_external_fd, gpu->has_android_buffer, gpu->extensions);
    return (*env)->NewStringUTF(env, report);
}

// Returns { AHardwareBuffer pointer, path } where path is 1 (direct: SurfaceFlinger
// received the chroot dma-buf itself) or 2 (copy: the dma-buf was imported into the
// Adreno driver and copied into a gralloc buffer). path 0 means failure.
JNIEXPORT jlongArray JNICALL Java_L2Probe_nativeExportDisplay(JNIEnv *env, jclass cls, jint fd,
                                                              jint width, jint height,
                                                              jint stride_px,
                                                              jlong target_wrapper) {
    (void)cls;
    jlong result[2] = {0, 0};
    AHardwareBuffer_Desc desc = {
        .width = (uint32_t)width,
        .height = (uint32_t)height,
        .layers = 1,
        .format = AHARDWAREBUFFER_FORMAT_R8G8B8A8_UNORM,
        .usage = AHB_USAGE_DISPLAY,
        .stride = (uint32_t)stride_px,
    };
    native_handle_t *handle = native_handle_create(1, 0);
    if (handle == NULL) {
        throw_illegal(env, "cannot allocate the native handle");
        return NULL;
    }
    handle->data[0] = fd;
    AHardwareBuffer *buffer = NULL;
    int rc = AHardwareBuffer_createFromHandle(&desc, handle, L2_CREATE_FROM_HANDLE_CLONE, &buffer);
    if (rc != 0) {
        // The other gralloc entry point (take an unregistered handle) is measured
        // too, so the refusal is not an artefact of one method.
        int take = AHardwareBuffer_createFromHandle(&desc, handle, L2_CREATE_FROM_HANDLE_REGISTER,
                                                    &buffer);
        printf("probe: createFromHandle clone=%d register=%d\n", rc, take);
        rc = take;
    }
    native_handle_delete(handle);
    if (rc == 0 && buffer != NULL) {
        printf("probe: direct createFromHandle ok\n");
        result[0] = wrapper_for(buffer);
        result[1] = 1;
        if (result[0] == 0) {
            AHardwareBuffer_release(buffer);
            throw_illegal(env, "cannot wrap the imported buffer for Java");
            return NULL;
        }
        jlongArray array = (*env)->NewLongArray(env, 2);
        (*env)->SetLongArrayRegion(env, array, 0, 2, result);
        return array;
    }
    printf("probe: direct createFromHandle refused rc=%d, falling back to import+copy\n", rc);
    if (gpu_init() != 0 || !gpu->has_external_fd || !gpu->has_android_buffer) {
        throw_illegal(env, "the Adreno Vulkan driver cannot import the dma-buf");
        return NULL;
    }
    if (import_and_copy(fd, (uint32_t)width, (uint32_t)height, (uint32_t)stride_px,
                        as_buffer(target_wrapper)) != 0) {
        throw_illegal(env, "the Adreno import and copy failed");
        return NULL;
    }
    printf("probe: import+copy ok\n");
    result[0] = target_wrapper;
    result[1] = 2;
    jlongArray array = (*env)->NewLongArray(env, 2);
    (*env)->SetLongArrayRegion(env, array, 0, 2, result);
    return array;
}

// Allocates the buffer the chroot will render into, as a Java HardwareBuffer.
// Returns the wrapper pointer and the dma-buf fd.
JNIEXPORT jlongArray JNICALL Java_L2Probe_nativeAllocate(JNIEnv *env, jclass cls, jint width,
                                                        jint height) {
    (void)cls;
    jlong result[3] = {0, -1, 0};
    AHardwareBuffer_Desc desc = {
        .width = (uint32_t)width,
        .height = (uint32_t)height,
        .layers = 1,
        .format = AHARDWAREBUFFER_FORMAT_R8G8B8A8_UNORM,
        .usage = AHB_USAGE_DISPLAY | AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN |
                 AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN,
    };
    AHardwareBuffer *buffer = NULL;
    int rc = AHardwareBuffer_allocate(&desc, &buffer);
    if (rc != 0 || buffer == NULL) {
        throw_illegal(env, "cannot allocate the Android buffer");
        return NULL;
    }
    AHardwareBuffer_describe(buffer, &desc);
    const native_handle_t *handle = AHardwareBuffer_getNativeHandle(buffer);
    if (handle == NULL || handle->numFds < 1) {
        AHardwareBuffer_release(buffer);
        throw_illegal(env, "the Android buffer carries no dma-buf");
        return NULL;
    }
    int fd = dup(handle->data[0]);
    if (fd < 0) {
        AHardwareBuffer_release(buffer);
        throw_illegal(env, "cannot duplicate the dma-buf");
        return NULL;
    }
    jlong wrapper = wrapper_for(buffer);
    if (wrapper == 0) {
        close(fd);
        AHardwareBuffer_release(buffer);
        throw_illegal(env, "cannot wrap the buffer for Java");
        return NULL;
    }
    printf("probe: allocated %ux%u stride_px=%u fds=%d\n", desc.width, desc.height, desc.stride,
           handle->numFds);
    result[0] = wrapper;
    result[1] = fd;
    result[2] = desc.stride;
    jlongArray array = (*env)->NewLongArray(env, 3);
    (*env)->SetLongArrayRegion(env, array, 0, 3, result);
    return array;
}

// Allocates a dma-buf outside gralloc (the system heap) and fills it through the
// CPU. Its point is the display path: a buffer that no gralloc allocation made,
// like the one a foreign GPU driver would hand over. Returns { fd, stride_px }.
JNIEXPORT jlongArray JNICALL Java_L2Probe_nativeForeignBuffer(JNIEnv *env, jclass cls, jint width,
                                                             jint height) {
    (void)cls;
    int heap = open("/dev/dma_heap/system", O_RDONLY | O_CLOEXEC);
    if (heap < 0) {
        throw_illegal(env, "cannot open /dev/dma_heap/system");
        return NULL;
    }
    struct dma_heap_allocation_data request = {
        .len = (uint64_t)width * (uint64_t)height * 4,
        .fd_flags = O_RDWR | O_CLOEXEC,
    };
    if (ioctl(heap, DMA_HEAP_IOCTL_ALLOC, &request) != 0) {
        close(heap);
        throw_illegal(env, "the system heap refused the allocation");
        return NULL;
    }
    close(heap);
    size_t bytes = (size_t)width * (size_t)height * 4;
    uint8_t *pixels = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_SHARED, request.fd, 0);
    if (pixels == MAP_FAILED) {
        close(request.fd);
        throw_illegal(env, "cannot map the system heap buffer");
        return NULL;
    }
    for (int y = 0; y < height; y++) {
        for (int x = 0; x < width; x++) {
            uint8_t *pixel = pixels + ((size_t)y * (size_t)width + (size_t)x) * 4;
            int right = x >= width / 2, bottom = y >= height / 2;
            pixel[0] = (!bottom && !right) ? 255 : (bottom && right) ? 255 : 0;
            pixel[1] = (!bottom && right) ? 255 : (bottom && right) ? 255 : 0;
            pixel[2] = (bottom && !right) ? 255 : (bottom && right) ? 255 : 0;
            pixel[3] = 255;
        }
    }
    msync(pixels, bytes, MS_SYNC);
    munmap(pixels, bytes);
    printf("probe: foreign buffer %dx%d fd=%d stride_px=%d\n", width, height, request.fd, width);
    jlong result[2] = {request.fd, width};
    jlongArray array = (*env)->NewLongArray(env, 2);
    (*env)->SetLongArrayRegion(env, array, 0, 2, result);
    return array;
}

// Reads the quadrants back through the CPU. This is the verification step, not
// the display path: it proves the pixels the chroot wrote are in this buffer.
JNIEXPORT jint JNICALL Java_L2Probe_nativeCheckBuffer(JNIEnv *env, jclass cls, jlong wrapper,
                                                      jint width, jint height) {
    (void)cls;
    (void)env;
    AHardwareBuffer *buffer = as_buffer(wrapper);
    void *pixels = NULL;
    int rc = AHardwareBuffer_lock(buffer, AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN, -1, NULL, &pixels);
    if (rc != 0) {
        fprintf(stderr, "probe: error: AHardwareBuffer_lock = %d\n", rc);
        return -1;
    }
    AHardwareBuffer_Desc desc;
    AHardwareBuffer_describe(buffer, &desc);
    const uint8_t *base = pixels;
    struct { uint32_t x, y; uint8_t r, g, b; } samples[] = {
        {(uint32_t)width / 4, (uint32_t)height / 4, 255, 0, 0},
        {3 * (uint32_t)width / 4, (uint32_t)height / 4, 0, 255, 0},
        {(uint32_t)width / 4, 3 * (uint32_t)height / 4, 0, 0, 255},
        {3 * (uint32_t)width / 4, 3 * (uint32_t)height / 4, 255, 255, 255},
    };
    int ok = 1;
    for (size_t i = 0; i < sizeof(samples) / sizeof(samples[0]); i++) {
        const uint8_t *pixel = base + ((size_t)samples[i].y * desc.stride + samples[i].x) * 4;
        printf("probe: cpu pixel %zu at %u,%u = %u,%u,%u (want %u,%u,%u)\n", i, samples[i].x,
               samples[i].y, pixel[0], pixel[1], pixel[2], samples[i].r, samples[i].g,
               samples[i].b);
        if (pixel[0] != samples[i].r || pixel[1] != samples[i].g || pixel[2] != samples[i].b) ok = 0;
    }
    AHardwareBuffer_unlock(buffer, NULL);
    return ok;
}

// Fills the buffer with the quadrants through the CPU. Used by the self-test mode,
// which checks the display path without the chroot.
JNIEXPORT jint JNICALL Java_L2Probe_nativeFillBuffer(JNIEnv *env, jclass cls, jlong wrapper,
                                                     jint width, jint height) {
    (void)env;
    (void)cls;
    AHardwareBuffer *buffer = as_buffer(wrapper);
    void *pixels = NULL;
    int rc = AHardwareBuffer_lock(buffer, AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN, -1, NULL, &pixels);
    if (rc != 0) {
        fprintf(stderr, "probe: error: AHardwareBuffer_lock = %d\n", rc);
        return -1;
    }
    AHardwareBuffer_Desc desc;
    AHardwareBuffer_describe(buffer, &desc);
    uint8_t *base = pixels;
    for (uint32_t y = 0; y < (uint32_t)height; y++) {
        for (uint32_t x = 0; x < (uint32_t)width; x++) {
            uint8_t *pixel = base + ((size_t)y * desc.stride + x) * 4;
            if (y < (uint32_t)height / 2) {
                if (x < (uint32_t)width / 2) { pixel[0] = 255; pixel[1] = 0; pixel[2] = 0; }
                else { pixel[0] = 0; pixel[1] = 255; pixel[2] = 0; }
            } else {
                if (x < (uint32_t)width / 2) { pixel[0] = 0; pixel[1] = 0; pixel[2] = 255; }
                else { pixel[0] = 255; pixel[1] = 255; pixel[2] = 255; }
            }
            pixel[3] = 255;
        }
    }
    AHardwareBuffer_unlock(buffer, NULL);
    return 1;
}

JNIEXPORT jlong JNICALL Java_L2Probe_nativeInode(JNIEnv *env, jclass cls, jint fd) {
    (void)env;
    (void)cls;
    struct stat status;
    if (fstat(fd, &status) != 0) return -1;
    return (jlong)status.st_ino;
}

// Forks the chroot producer in a private mount namespace. The parent keeps the
// pid; the child execs immediately and never touches the JVM again.
JNIEXPORT jint JNICALL Java_L2Probe_nativeStartProducer(JNIEnv *env, jclass cls, jstring rootfs,
                                                       jstring socket_name, jstring mode) {
    (void)cls;
    const char *root = (*env)->GetStringUTFChars(env, rootfs, NULL);
    const char *name = (*env)->GetStringUTFChars(env, socket_name, NULL);
    const char *mode_text = (*env)->GetStringUTFChars(env, mode, NULL);
    if (root == NULL || name == NULL || mode_text == NULL) {
        throw_illegal(env, "cannot read the producer arguments");
        return -1;
    }
    char root_copy[1024];
    snprintf(root_copy, sizeof(root_copy), "%s", root);
    char mode_copy[16];
    char name_copy[108];
    snprintf(mode_copy, sizeof(mode_copy), "%s", mode_text);
    snprintf(name_copy, sizeof(name_copy), "%s", name);
    (*env)->ReleaseStringUTFChars(env, rootfs, root);
    (*env)->ReleaseStringUTFChars(env, socket_name, name);
    (*env)->ReleaseStringUTFChars(env, mode, mode_text);

    pid_t pid = fork();
    if (pid < 0) {
        throw_illegal(env, "cannot fork the producer");
        return -1;
    }
    if (pid == 0) {
        char *const arguments[] = {"l2-producer", mode_copy, name_copy, NULL};
        char *const environment[] = {
            "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "HOME=/root",
            "LANG=C.UTF-8",
            NULL,
        };
        l2_enter_chroot(root_copy, "/opt/l2/l2-producer", arguments, environment);
    }
    return (jint)pid;
}

// Runs any program inside the rootfs, the same way the producer is started.
// Used for the rootfs setup (package install, producer build) from run-device.sh.
JNIEXPORT jint JNICALL Java_L2Probe_nativeRunInChroot(JNIEnv *env, jclass cls, jstring rootfs,
                                                     jobjectArray argv) {
    (void)cls;
    enum { MAX_ARGS = 64, MAX_ARG_LEN = 4096 };
    const char *root = (*env)->GetStringUTFChars(env, rootfs, NULL);
    if (root == NULL) {
        throw_illegal(env, "cannot read the rootfs path");
        return -1;
    }
    char root_copy[1024];
    snprintf(root_copy, sizeof(root_copy), "%s", root);
    (*env)->ReleaseStringUTFChars(env, rootfs, root);
    jsize count = (*env)->GetArrayLength(env, argv);
    if (count < 1 || count >= MAX_ARGS) {
        throw_illegal(env, "bad argument list");
        return -1;
    }
    static char storage[MAX_ARGS][MAX_ARG_LEN];
    char *arguments[MAX_ARGS + 1];
    for (jsize i = 0; i < count; i++) {
        jstring item = (jstring)(*env)->GetObjectArrayElement(env, argv, i);
        const char *text = (*env)->GetStringUTFChars(env, item, NULL);
        if (text == NULL) {
            throw_illegal(env, "cannot read an argument");
            return -1;
        }
        snprintf(storage[i], sizeof(storage[i]), "%s", text);
        (*env)->ReleaseStringUTFChars(env, item, text);
        (*env)->DeleteLocalRef(env, item);
        arguments[i] = storage[i];
    }
    arguments[count] = NULL;
    pid_t pid = fork();
    if (pid < 0) {
        throw_illegal(env, "cannot fork the chroot program");
        return -1;
    }
    if (pid == 0) {
        char *const environment[] = {
            "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "HOME=/root",
            "LANG=C.UTF-8",
            "DEBIAN_FRONTEND=noninteractive",
            NULL,
        };
        l2_enter_chroot(root_copy, arguments[0], arguments, environment);
    }
    return (jint)pid;
}

JNIEXPORT jint JNICALL Java_L2Probe_nativeWaitProducer(JNIEnv *env, jclass cls, jint pid) {
    (void)env;
    (void)cls;
    int status = 0;
    if (waitpid((pid_t)pid, &status, 0) < 0) return -1;
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    return 128 + (WIFSIGNALED(status) ? WTERMSIG(status) : 0);
}
