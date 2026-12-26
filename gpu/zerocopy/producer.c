// SPDX-License-Identifier: MPL-2.0
// Chroot side of the L2 probe: allocates a linear RGBA8888 dma-buf with the
// distribution's Vulkan driver (Mesa Turnip on KGSL), writes a known pattern with
// the GPU, and hands the buffer to the Android probe over an abstract unix socket.
// In import mode it does the opposite: it receives a buffer allocated by Android
// (gralloc) and writes the same pattern into it.
//
// usage: l2-producer selftest
//        l2-producer export <socket-name>
//        l2-producer import <socket-name>
//
// Every line of the report is prefixed "producer: " so the run script can keep it.
#define _GNU_SOURCE
#include "wire.h"

#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include <vulkan/vulkan.h>

#define SIZE 256u
#define FORMAT VK_FORMAT_R8G8B8A8_UNORM

static VkInstance instance;
static VkPhysicalDevice physical;
static VkDevice device;
static VkQueue queue;
static uint32_t queue_family;
static char driver_name[256] = "unknown";
static int has_dma_buf;     /* VK_EXT_external_memory_dma_buf */
static int has_external_fd; /* VK_KHR_external_memory_fd */
static PFN_vkGetMemoryFdKHR get_memory_fd;
static PFN_vkGetMemoryFdPropertiesKHR get_memory_fd_properties;

static void die(const char *what) {
    fprintf(stderr, "error: %s\n", what);
    exit(1);
}

static void die_vk(const char *what, VkResult result) {
    fprintf(stderr, "error: %s: VkResult %d\n", what, (int)result);
    exit(1);
}

#define CHECK(call)                                     \
    do {                                                \
        VkResult r_ = (call);                           \
        if (r_ != VK_SUCCESS) die_vk(#call, r_);        \
    } while (0)

static int extension_present(const VkExtensionProperties *list, uint32_t count, const char *name) {
    for (uint32_t i = 0; i < count; i++) {
        if (strcmp(list[i].extensionName, name) == 0) return 1;
    }
    return 0;
}

static void init_vulkan(void) {
    VkApplicationInfo app = {
        .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
        .apiVersion = VK_API_VERSION_1_1,
    };
    const char *instance_extensions[] = {
        VK_KHR_EXTERNAL_MEMORY_CAPABILITIES_EXTENSION_NAME,
        VK_KHR_GET_PHYSICAL_DEVICE_PROPERTIES_2_EXTENSION_NAME,
    };
    VkInstanceCreateInfo instance_info = {
        .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
        .pApplicationInfo = &app,
        .enabledExtensionCount = 2,
        .ppEnabledExtensionNames = instance_extensions,
    };
    CHECK(vkCreateInstance(&instance_info, NULL, &instance));

    // Every device found is printed, so the log proves what the loader offered.
    // The one used is the first real GPU (never a CPU rasterizer) that can export
    // its memory as a file descriptor; a CPU device would only ever hand back
    // system memory, which proves nothing about the GPU.
    uint32_t count = 8;
    VkPhysicalDevice devices[8];
    VkResult result = vkEnumeratePhysicalDevices(instance, &count, devices);
    if (result != VK_SUCCESS && result != VK_INCOMPLETE) die_vk("vkEnumeratePhysicalDevices", result);
    if (count == 0) die("no Vulkan physical device");
    uint32_t cpu_candidate = count;
    for (uint32_t i = 0; i < count; i++) {
        uint32_t families = 16;
        VkQueueFamilyProperties families_info[16];
        vkGetPhysicalDeviceQueueFamilyProperties(devices[i], &families, families_info);
        uint32_t graphics = families;
        for (uint32_t f = 0; f < families; f++) {
            if (families_info[f].queueFlags & VK_QUEUE_GRAPHICS_BIT) {
                graphics = f;
                break;
            }
        }
        if (graphics == families) continue;
        VkPhysicalDeviceProperties candidate;
        vkGetPhysicalDeviceProperties(devices[i], &candidate);
        uint32_t ext_count = 0;
        CHECK(vkEnumerateDeviceExtensionProperties(devices[i], NULL, &ext_count, NULL));
        VkExtensionProperties *extensions = calloc(ext_count ? ext_count : 1, sizeof(*extensions));
        if (extensions == NULL) die("cannot allocate the extension list");
        CHECK(vkEnumerateDeviceExtensionProperties(devices[i], NULL, &ext_count, extensions));
        int fd = extension_present(extensions, ext_count, VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME);
        int dmabuf = extension_present(extensions, ext_count, VK_EXT_EXTERNAL_MEMORY_DMA_BUF_EXTENSION_NAME);
        free(extensions);
        printf("producer: device %u name=%s type=%d external_fd=%d dma_buf=%d\n", i,
               candidate.deviceName, (int)candidate.deviceType, fd, dmabuf);
        if (!(fd || dmabuf)) continue;
        if (candidate.deviceType == VK_PHYSICAL_DEVICE_TYPE_CPU) {
            if (cpu_candidate == count) cpu_candidate = i;
            continue;
        }
        if (physical == VK_NULL_HANDLE) {
            physical = devices[i];
            queue_family = graphics;
        }
    }
    if (physical == VK_NULL_HANDLE && cpu_candidate != count) {
        physical = devices[cpu_candidate];
        printf("producer: warning: only a CPU device exports memory\n");
        uint32_t families = 16;
        VkQueueFamilyProperties families_info[16];
        vkGetPhysicalDeviceQueueFamilyProperties(physical, &families, families_info);
        for (uint32_t f = 0; f < families; f++) {
            if (families_info[f].queueFlags & VK_QUEUE_GRAPHICS_BIT) {
                queue_family = f;
                break;
            }
        }
    }
    if (physical == VK_NULL_HANDLE) die("no Vulkan device exports its memory as a file descriptor");

    VkPhysicalDeviceProperties properties;
    vkGetPhysicalDeviceProperties(physical, &properties);
    snprintf(driver_name, sizeof(driver_name), "%s", properties.deviceName);
    uint32_t ext_count = 0;
    CHECK(vkEnumerateDeviceExtensionProperties(physical, NULL, &ext_count, NULL));
    VkExtensionProperties *extensions = calloc(ext_count ? ext_count : 1, sizeof(*extensions));
    if (extensions == NULL) die("cannot allocate the extension list");
    CHECK(vkEnumerateDeviceExtensionProperties(physical, NULL, &ext_count, extensions));
    has_dma_buf = extension_present(extensions, ext_count,
                                    VK_EXT_EXTERNAL_MEMORY_DMA_BUF_EXTENSION_NAME);
    has_external_fd = extension_present(extensions, ext_count,
                                        VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME);
    free(extensions);

    const char *device_extensions[2] = {
        VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME,
        VK_EXT_EXTERNAL_MEMORY_DMA_BUF_EXTENSION_NAME,
    };
    uint32_t device_extension_count = 0;
    if (has_external_fd) device_extensions[device_extension_count++] = device_extensions[0];
    if (has_dma_buf) device_extensions[device_extension_count++] = device_extensions[1];

    float priority = 1.0f;
    VkDeviceQueueCreateInfo queue_info = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueFamilyIndex = queue_family,
        .queueCount = 1,
        .pQueuePriorities = &priority,
    };
    VkDeviceCreateInfo device_info = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .queueCreateInfoCount = 1,
        .pQueueCreateInfos = &queue_info,
        .enabledExtensionCount = device_extension_count,
        .ppEnabledExtensionNames = device_extensions,
    };
    CHECK(vkCreateDevice(physical, &device_info, NULL, &device));
    vkGetDeviceQueue(device, queue_family, 0, &queue);
    if (has_external_fd) {
        get_memory_fd = (PFN_vkGetMemoryFdKHR)vkGetDeviceProcAddr(device, "vkGetMemoryFdKHR");
        get_memory_fd_properties = (PFN_vkGetMemoryFdPropertiesKHR)vkGetDeviceProcAddr(
            device, "vkGetMemoryFdPropertiesKHR");
        if (get_memory_fd == NULL || get_memory_fd_properties == NULL)
            die("the driver advertises the external memory extensions but exports no entry points");
    }
}

static uint32_t memory_type(uint32_t bits, VkMemoryPropertyFlags wanted) {
    VkPhysicalDeviceMemoryProperties properties;
    vkGetPhysicalDeviceMemoryProperties(physical, &properties);
    for (uint32_t i = 0; i < properties.memoryTypeCount; i++) {
        if ((bits & (1u << i)) == 0) continue;
        if ((properties.memoryTypes[i].propertyFlags & wanted) == wanted) return i;
    }
    die("no memory type with the requested properties");
    return 0;
}

static VkCommandBuffer begin_commands(VkCommandPool pool) {
    VkCommandBufferAllocateInfo allocate = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = pool,
        .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY,
        .commandBufferCount = 1,
    };
    VkCommandBuffer command;
    CHECK(vkAllocateCommandBuffers(device, &allocate, &command));
    VkCommandBufferBeginInfo begin = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    CHECK(vkBeginCommandBuffer(command, &begin));
    return command;
}

static void submit_and_wait(VkCommandBuffer command) {
    CHECK(vkEndCommandBuffer(command));
    VkFenceCreateInfo fence_info = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    VkFence fence;
    CHECK(vkCreateFence(device, &fence_info, NULL, &fence));
    VkSubmitInfo submit = {
        .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
        .commandBufferCount = 1,
        .pCommandBuffers = &command,
    };
    CHECK(vkQueueSubmit(queue, 1, &submit, fence));
    CHECK(vkWaitForFences(device, 1, &fence, VK_TRUE, 5000000000ull));
    vkDestroyFence(device, fence, NULL);
}

// Quadrants: red, green / blue, white. The Android probe checks these pixels on
// the screenshot, so a copy that never reached the display cannot pass.
static void fill_pattern(uint8_t *pixels, uint32_t width, uint32_t height, uint32_t stride_px) {
    for (uint32_t y = 0; y < height; y++) {
        for (uint32_t x = 0; x < width; x++) {
            uint8_t *pixel = pixels + (size_t)y * stride_px * 4 + (size_t)x * 4;
            if (y < height / 2) {
                if (x < width / 2) { pixel[0] = 255; pixel[1] = 0; pixel[2] = 0; }
                else { pixel[0] = 0; pixel[1] = 255; pixel[2] = 0; }
            } else {
                if (x < width / 2) { pixel[0] = 0; pixel[1] = 0; pixel[2] = 255; }
                else { pixel[0] = 255; pixel[1] = 255; pixel[2] = 255; }
            }
            pixel[3] = 255;
        }
    }
}

// Image, staging buffer and copy of the pattern. external selects an image whose
// memory can be exported/imported as a dma-buf.
struct frame {
    VkImage image;
    VkDeviceMemory memory;
    int fd;
    uint32_t stride_px;
    uint32_t row_pitch;
};

static struct frame make_frame(int external) {
    struct frame frame = {.image = VK_NULL_HANDLE, .memory = VK_NULL_HANDLE, .fd = -1};
    VkExternalMemoryImageCreateInfo external_info = {
        .sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO,
        .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT,
    };
    VkImageCreateInfo image_info = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
        .pNext = external ? &external_info : NULL,
        .imageType = VK_IMAGE_TYPE_2D,
        .format = FORMAT,
        .extent = {SIZE, SIZE, 1},
        .mipLevels = 1,
        .arrayLayers = 1,
        .samples = VK_SAMPLE_COUNT_1_BIT,
        .tiling = VK_IMAGE_TILING_LINEAR,
        .usage = VK_IMAGE_USAGE_TRANSFER_DST_BIT,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED,
    };
    CHECK(vkCreateImage(device, &image_info, NULL, &frame.image));

    VkMemoryRequirements requirements;
    vkGetImageMemoryRequirements(device, frame.image, &requirements);
    VkMemoryDedicatedAllocateInfo dedicated = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO,
        .image = frame.image,
    };
    VkExportMemoryAllocateInfo export_info = {
        .sType = VK_STRUCTURE_TYPE_EXPORT_MEMORY_ALLOCATE_INFO,
        .pNext = &dedicated,
        .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT,
    };
    const void *chain = external ? (const void *)&export_info : (const void *)&dedicated;
    VkMemoryAllocateInfo allocate = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .pNext = chain,
        .allocationSize = requirements.size,
        .memoryTypeIndex = memory_type(requirements.memoryTypeBits, 0),
    };
    CHECK(vkAllocateMemory(device, &allocate, NULL, &frame.memory));
    CHECK(vkBindImageMemory(device, frame.image, frame.memory, 0));

    VkImageSubresource subresource = {.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT};
    VkSubresourceLayout layout;
    vkGetImageSubresourceLayout(device, frame.image, &subresource, &layout);
    if (layout.rowPitch % 4 != 0) die("the driver's linear row pitch is not a whole number of pixels");
    if (layout.offset != 0) die("the driver's linear plane starts at a non-zero offset");
    frame.row_pitch = (uint32_t)layout.rowPitch;
    frame.stride_px = frame.row_pitch / 4;

    if (external) {
        VkMemoryGetFdInfoKHR fd_info = {
            .sType = VK_STRUCTURE_TYPE_MEMORY_GET_FD_INFO_KHR,
            .memory = frame.memory,
            .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT,
        };
        CHECK(get_memory_fd(device, &fd_info, &frame.fd));
    }
    return frame;
}

// Writes the pattern into frame->image with the GPU, through a host-visible
// staging buffer, then flushes the transfer writes.
static void render_pattern(struct frame *frame) {
    size_t staging_size = (size_t)SIZE * 4 * SIZE;
    VkBufferCreateInfo buffer_info = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
        .size = staging_size,
        .usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT,
    };
    VkBuffer staging;
    CHECK(vkCreateBuffer(device, &buffer_info, NULL, &staging));
    VkMemoryRequirements buffer_requirements;
    vkGetBufferMemoryRequirements(device, staging, &buffer_requirements);
    VkMemoryAllocateInfo buffer_allocate = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize = buffer_requirements.size,
        .memoryTypeIndex = memory_type(buffer_requirements.memoryTypeBits,
                                       VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT |
                                           VK_MEMORY_PROPERTY_HOST_COHERENT_BIT),
    };
    VkDeviceMemory buffer_memory;
    CHECK(vkAllocateMemory(device, &buffer_allocate, NULL, &buffer_memory));
    CHECK(vkBindBufferMemory(device, staging, buffer_memory, 0));

    void *mapped = NULL;
    CHECK(vkMapMemory(device, buffer_memory, 0, VK_WHOLE_SIZE, 0, &mapped));
    fill_pattern(mapped, SIZE, SIZE, SIZE);
    vkUnmapMemory(device, buffer_memory);

    VkCommandPoolCreateInfo pool_info = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
        .queueFamilyIndex = queue_family,
    };
    VkCommandPool pool;
    CHECK(vkCreateCommandPool(device, &pool_info, NULL, &pool));
    VkCommandBuffer command = begin_commands(pool);
    VkImageMemoryBarrier to_transfer = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
        .srcAccessMask = 0,
        .dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
        .oldLayout = VK_IMAGE_LAYOUT_UNDEFINED,
        .newLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
        .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .image = frame->image,
        .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1},
    };
    vkCmdPipelineBarrier(command, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT,
                         VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 0, NULL, 0, NULL, 1, &to_transfer);
    VkBufferImageCopy region = {
        .imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
        .imageExtent = {SIZE, SIZE, 1},
    };
    vkCmdCopyBufferToImage(command, staging, frame->image,
                           VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region);
    VkMemoryBarrier flush = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_MEMORY_READ_BIT,
    };
    vkCmdPipelineBarrier(command, VK_PIPELINE_STAGE_TRANSFER_BIT,
                         VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, 0, 1, &flush, 0, NULL, 0, NULL);
    submit_and_wait(command);
    vkDestroyCommandPool(device, pool, NULL);
    vkDestroyBuffer(device, staging, NULL);
    vkFreeMemory(device, buffer_memory, NULL);
}

static struct frame import_frame(int fd, const struct l2_header *header) {
    struct frame frame = {.image = VK_NULL_HANDLE, .memory = VK_NULL_HANDLE, .fd = fd};
    VkExternalMemoryImageCreateInfo external_info = {
        .sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO,
        .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT,
    };
    VkImageCreateInfo image_info = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
        .pNext = &external_info,
        .imageType = VK_IMAGE_TYPE_2D,
        .format = FORMAT,
        .extent = {header->width, header->height, 1},
        .mipLevels = 1,
        .arrayLayers = 1,
        .samples = VK_SAMPLE_COUNT_1_BIT,
        .tiling = VK_IMAGE_TILING_LINEAR,
        .usage = VK_IMAGE_USAGE_TRANSFER_DST_BIT,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED,
    };
    CHECK(vkCreateImage(device, &image_info, NULL, &frame.image));

    VkImageSubresource subresource = {.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT};
    VkSubresourceLayout layout;
    vkGetImageSubresourceLayout(device, frame.image, &subresource, &layout);
    if (layout.rowPitch != (uint64_t)header->stride_px * 4) {
        fprintf(stderr,
                "error: imported buffer stride %" PRIu32 " px does not match the driver's linear "
                "row pitch %" PRIu64 "\n",
                header->stride_px, (uint64_t)layout.rowPitch);
        exit(3);
    }
    if (layout.offset != 0) die("the imported image expects a non-zero offset");

    VkMemoryRequirements requirements;
    vkGetImageMemoryRequirements(device, frame.image, &requirements);
    VkMemoryFdPropertiesKHR fd_properties = {.sType = VK_STRUCTURE_TYPE_MEMORY_FD_PROPERTIES_KHR};
    CHECK(get_memory_fd_properties(device, VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT, fd,
                                  &fd_properties));
    uint32_t bits = requirements.memoryTypeBits & fd_properties.memoryTypeBits;
    if (bits == 0) die("the imported dma-buf has no memory type in common with the image");
    VkMemoryDedicatedAllocateInfo dedicated = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO,
        .image = frame.image,
    };
    VkImportMemoryFdInfoKHR import_info = {
        .sType = VK_STRUCTURE_TYPE_IMPORT_MEMORY_FD_INFO_KHR,
        .pNext = &dedicated,
        .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT,
        .fd = fd,
    };
    VkMemoryAllocateInfo allocate = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .pNext = &import_info,
        .allocationSize = requirements.size,
        .memoryTypeIndex = memory_type(bits, 0),
    };
    CHECK(vkAllocateMemory(device, &allocate, NULL, &frame.memory));
    CHECK(vkBindImageMemory(device, frame.image, frame.memory, 0));
    frame.row_pitch = (uint32_t)layout.rowPitch;
    frame.stride_px = header->stride_px;
    return frame;
}

static void capabilities(void) {
    printf("producer: driver=%s dma_buf=%s external_fd=%s\n", driver_name,
           has_dma_buf ? "yes" : "no", has_external_fd ? "yes" : "no");
}

static void selftest(void) {
    struct frame frame = make_frame(0);
    render_pattern(&frame);
    void *mapped = NULL;
    // Read the staging copy back through a host-visible buffer.
    VkBufferCreateInfo buffer_info = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
        .size = (size_t)SIZE * 4 * SIZE,
        .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT,
    };
    VkBuffer readback;
    CHECK(vkCreateBuffer(device, &buffer_info, NULL, &readback));
    VkMemoryRequirements buffer_requirements;
    vkGetBufferMemoryRequirements(device, readback, &buffer_requirements);
    VkMemoryAllocateInfo buffer_allocate = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize = buffer_requirements.size,
        .memoryTypeIndex = memory_type(buffer_requirements.memoryTypeBits,
                                       VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT |
                                           VK_MEMORY_PROPERTY_HOST_COHERENT_BIT),
    };
    VkDeviceMemory buffer_memory;
    CHECK(vkAllocateMemory(device, &buffer_allocate, NULL, &buffer_memory));
    CHECK(vkBindBufferMemory(device, readback, buffer_memory, 0));
    VkCommandPoolCreateInfo pool_info = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
        .queueFamilyIndex = queue_family,
    };
    VkCommandPool pool;
    CHECK(vkCreateCommandPool(device, &pool_info, NULL, &pool));
    VkCommandBuffer command = begin_commands(pool);
    VkImageMemoryBarrier to_source = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT,
        .oldLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
        .newLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
        .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .image = frame.image,
        .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1},
    };
    vkCmdPipelineBarrier(command, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, 0,
                         0, NULL, 0, NULL, 1, &to_source);
    VkBufferImageCopy region = {
        .imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
        .imageExtent = {SIZE, SIZE, 1},
    };
    vkCmdCopyImageToBuffer(command, frame.image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, readback, 1,
                           &region);
    VkMemoryBarrier host = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_HOST_READ_BIT,
    };
    vkCmdPipelineBarrier(command, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 1,
                         &host, 0, NULL, 0, NULL);
    submit_and_wait(command);
    vkDestroyCommandPool(device, pool, NULL);
    CHECK(vkMapMemory(device, buffer_memory, 0, VK_WHOLE_SIZE, 0, &mapped));
    const uint8_t *pixels = mapped;
    struct { uint32_t x, y; uint8_t r, g, b; } samples[] = {
        {SIZE / 4, SIZE / 4, 255, 0, 0},
        {3 * SIZE / 4, SIZE / 4, 0, 255, 0},
        {SIZE / 4, 3 * SIZE / 4, 0, 0, 255},
        {3 * SIZE / 4, 3 * SIZE / 4, 255, 255, 255},
    };
    for (size_t i = 0; i < sizeof(samples) / sizeof(samples[0]); i++) {
        const uint8_t *pixel = pixels + ((size_t)samples[i].y * SIZE + samples[i].x) * 4;
        if (pixel[0] != samples[i].r || pixel[1] != samples[i].g || pixel[2] != samples[i].b) {
            fprintf(stderr, "error: selftest pixel %zu is %u,%u,%u\n", i, pixel[0], pixel[1],
                    pixel[2]);
            exit(1);
        }
    }
    vkUnmapMemory(device, buffer_memory);
    vkDestroyBuffer(device, readback, NULL);
    vkFreeMemory(device, buffer_memory, NULL);
    printf("producer: selftest ok\n");
}

static void require_dma_buf(void) {
    if (!has_dma_buf || !has_external_fd) {
        fprintf(stderr, "capability: driver=%s lacks %s%s%s\n", driver_name,
                has_dma_buf ? "" : VK_EXT_EXTERNAL_MEMORY_DMA_BUF_EXTENSION_NAME,
                (!has_dma_buf && !has_external_fd) ? " and " : "",
                has_external_fd ? "" : VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME);
        exit(3);
    }
}

static uint64_t inode_of(int fd) {
    struct stat status;
    if (fstat(fd, &status) != 0) die("cannot stat the dma-buf");
    return (uint64_t)status.st_ino;
}

static void export_flow(const char *socket_name) {
    require_dma_buf();
    struct frame frame = make_frame(1);
    render_pattern(&frame);
    struct l2_header header = {
        .magic = L2_WIRE_MAGIC,
        .version = L2_WIRE_VERSION,
        .role = L2_ROLE_EXPORT,
        .width = SIZE,
        .height = SIZE,
        .format = L2_WIRE_FORMAT_RGBA8888,
        .stride_px = frame.stride_px,
        .bpp = L2_WIRE_BPP,
        .inode = inode_of(frame.fd),
    };
    printf("producer: export fd_inode=%" PRIu64 " stride_px=%" PRIu32 " row_pitch=%" PRIu32 "\n",
           header.inode, frame.stride_px, frame.row_pitch);
    fflush(stdout);
    int sock = l2_connect(socket_name);
    if (sock < 0) die("cannot connect to the probe socket");
    if (l2_send(sock, &header, frame.fd) != 0) die("cannot send the dma-buf");
    char ack = 0;
    if (read(sock, &ack, 1) != 1) die("the probe did not acknowledge the buffer");
    close(sock);
    printf("producer: ack received\n");
    printf("producer: ok\n");
}

static void import_flow(const char *socket_name) {
    require_dma_buf();
    int sock = l2_connect(socket_name);
    if (sock < 0) die("cannot connect to the probe socket");
    struct l2_header header;
    int fd = -1;
    if (l2_recv(sock, &header, &fd) != 0) die("cannot receive the dma-buf");
    const char *why = NULL;
    if (l2_validate(&header, &why) != 0) {
        fprintf(stderr, "error: invalid header field %s\n", why);
        exit(1);
    }
    if (header.role != L2_ROLE_IMPORT) die("the probe announced the wrong role");
    printf("producer: import fd_inode=%" PRIu64 " stride_px=%" PRIu32 " size=%" PRIu32 "x%" PRIu32
           "\n",
           inode_of(fd), header.stride_px, header.width, header.height);
    fflush(stdout);
    struct frame frame = import_frame(fd, &header);
    render_pattern(&frame);
    printf("producer: rendered inode=%" PRIu64 " row_pitch=%" PRIu32 "\n", inode_of(fd),
           frame.row_pitch);
    if (write(sock, "a", 1) != 1) die("cannot acknowledge the import");
    close(sock);
    printf("producer: ok\n");
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s selftest|export <socket>|import <socket>\n", argv[0]);
        return 2;
    }
    if (strcmp(argv[1], "selftest") == 0) {
        init_vulkan();
        capabilities();
        selftest();
        return 0;
    }
    if (strcmp(argv[1], "export") == 0 || strcmp(argv[1], "import") == 0) {
        if (argc != 3) {
            fprintf(stderr, "usage: %s %s <socket>\n", argv[0], argv[1]);
            return 2;
        }
        init_vulkan();
        capabilities();
        if (strcmp(argv[1], "export") == 0) export_flow(argv[2]);
        else import_flow(argv[2]);
        return 0;
    }
    fprintf(stderr, "unknown mode %s\n", argv[1]);
    return 2;
}
