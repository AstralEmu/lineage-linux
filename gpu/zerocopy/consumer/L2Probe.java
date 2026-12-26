// SPDX-License-Identifier: MPL-2.0
// Android side of the L2 probe. It starts the chroot producer, receives (or
// sends) the dma-buf over an abstract unix socket, asks the native layer to turn
// it into an AHardwareBuffer, and puts that buffer on a SurfaceFlinger layer with
// SurfaceControl.Transaction.setBuffer. The layer stays for --hold seconds while
// the run script captures the display, and the marker file tells it when.
//
// All the SurfaceFlinger and HardwareBuffer members used here are hidden from the
// public SDK; they are reached by reflection because this class runs as a plain
// app_process on a rooted userdebug build, not as an installed app.
import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.net.LocalSocketAddress;
import android.os.ParcelFileDescriptor;
import java.io.File;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.lang.reflect.Constructor;
import java.lang.reflect.Method;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;

public final class L2Probe {
    static {
        System.load(System.getProperty("l2.lib", "/data/local/tmp/l2/libl2probe.so"));
    }

    private static native String nativeExtensions();

    private static native long[] nativeExportDisplay(int fd, int width, int height, int stride,
            long target);

    private static native long[] nativeAllocate(int width, int height);

    private static native int nativeCheckBuffer(long pointer, int width, int height);

    private static native long[] nativeForeignBuffer(int width, int height);

    private static native long nativeInode(int fd);

    private static native int nativeFillBuffer(long pointer, int width, int height);

    private static native int nativeStartProducer(String rootfs, String socket, String mode);

    private static native int nativeWaitProducer(int pid);

    private static native int nativeRunInChroot(String rootfs, String[] argv);

    private static final int SIZE = 256;
    private static final int MAGIC = 0x435A324C;
    private static final int VERSION = 1;
    private static final int ROLE_EXPORT = 1;
    private static final int ROLE_IMPORT = 2;
    private static final int HEADER_BYTES = 72;

    private static final class Header {
        int role;
        int width;
        int height;
        int format;
        int stride;
        int bpp;
        long inode;

        byte[] toBytes() {
            ByteBuffer buffer = ByteBuffer.allocate(HEADER_BYTES).order(ByteOrder.LITTLE_ENDIAN);
            buffer.putInt(MAGIC);
            buffer.putInt(VERSION);
            buffer.putInt(role);
            buffer.putInt(width);
            buffer.putInt(height);
            buffer.putInt(format);
            buffer.putInt(stride);
            buffer.putInt(bpp);
            buffer.putLong(inode);
            return buffer.array();
        }

        static Header fromBytes(byte[] bytes) {
            ByteBuffer buffer = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN);
            int magic = buffer.getInt();
            int version = buffer.getInt();
            if (magic != MAGIC) throw new IllegalStateException("bad header magic");
            if (version != VERSION) throw new IllegalStateException("bad header version");
            Header header = new Header();
            header.role = buffer.getInt();
            header.width = buffer.getInt();
            header.height = buffer.getInt();
            header.format = buffer.getInt();
            header.stride = buffer.getInt();
            header.bpp = buffer.getInt();
            header.inode = buffer.getLong();
            header.check();
            return header;
        }

        void check() {
            if (role != ROLE_EXPORT && role != ROLE_IMPORT) throw new IllegalStateException("bad role");
            if (width <= 0 || width > 4096 || height <= 0 || height > 4096)
                throw new IllegalStateException("bad size");
            if (format != 1) throw new IllegalStateException("bad format");
            if (bpp != 4) throw new IllegalStateException("bad bpp");
            if (stride < width || stride > 16384) throw new IllegalStateException("bad stride");
        }
    }

    private static LocalServerSocket listen(String name) throws Exception {
        return new LocalServerSocket(name);
    }

    private static byte[] readFully(InputStream in, int count) throws Exception {
        byte[] bytes = new byte[count];
        int offset = 0;
        while (offset < count) {
            int read = in.read(bytes, offset, count - offset);
            if (read < 0) throw new IllegalStateException("socket closed after " + offset + " bytes");
            offset += read;
        }
        return bytes;
    }

    private static Object wrapHardwareBuffer(long pointer) throws Exception {
        Class<?> bufferClass = Class.forName("android.hardware.HardwareBuffer");
        Constructor<?> constructor = bufferClass.getDeclaredConstructor(long.class);
        constructor.setAccessible(true);
        return constructor.newInstance(pointer);
    }

    // Creates the layer, sets the buffer, shows it, writes the marker and holds it.
    private static Object show(long pointer, int width, int height, String marker, String path,
                               int holdSeconds) throws Exception {
        Class<?> sessionClass = Class.forName("android.view.SurfaceSession");
        Object session = sessionClass.getConstructor().newInstance();
        Class<?> controlClass = Class.forName("android.view.SurfaceControl");
        Class<?> builderClass = Class.forName("android.view.SurfaceControl$Builder");
        Object builder = builderClass.getConstructor(sessionClass).newInstance(session);
        builderClass.getMethod("setName", String.class).invoke(builder, "L2 zero-copy probe");
        builderClass.getMethod("setBufferSize", int.class, int.class).invoke(builder, width, height);
        builderClass.getMethod("setFormat", int.class).invoke(builder, 1);
        Object surface = builderClass.getMethod("build").invoke(builder);

        Object buffer = wrapHardwareBuffer(pointer);
        Class<?> bufferClass = Class.forName("android.hardware.HardwareBuffer");
        Class<?> transactionClass = Class.forName("android.view.SurfaceControl$Transaction");
        Object transaction = transactionClass.getConstructor().newInstance();
        transactionClass.getMethod("setLayer", controlClass, int.class)
                .invoke(transaction, surface, Integer.MAX_VALUE);
        transactionClass.getMethod("setPosition", controlClass, float.class, float.class)
                .invoke(transaction, surface, 0f, 0f);
        transactionClass.getMethod("setBuffer", controlClass, bufferClass)
                .invoke(transaction, surface, buffer);
        transactionClass.getMethod("show", controlClass).invoke(transaction, surface);
        transactionClass.getMethod("apply").invoke(transaction);
        System.out.println("probe: layer shown path=" + path);

        if (marker != null) {
            // The rectangle lets the checker sample this layer and not the screen.
            try (FileOutputStream out = new FileOutputStream(marker)) {
                out.write(("shown " + path + " 0 0 " + width + " " + height + "\n").getBytes("UTF-8"));
            }
        }
        Thread.sleep(holdSeconds * 1000L);

        Object hide = transactionClass.getConstructor().newInstance();
        transactionClass.getMethod("hide", controlClass).invoke(hide, surface);
        transactionClass.getMethod("apply").invoke(hide);
        bufferClass.getMethod("close").invoke(buffer);
        return surface;
    }

    private static void export(String rootfs, String socket, String marker, int hold)
            throws Exception {
        LocalServerSocket server = listen(socket);
        int pid = nativeStartProducer(rootfs, socket, "export");
        if (pid < 0) throw new IllegalStateException("cannot start the producer");
        LocalSocket peer = server.accept();
        Header header = Header.fromBytes(readFully(peer.getInputStream(), HEADER_BYTES));
        FileDescriptor[] descriptors = peer.getAncillaryFileDescriptors();
        if (descriptors == null || descriptors.length != 1)
            throw new IllegalStateException("the producer sent no dma-buf");
        ParcelFileDescriptor received = ParcelFileDescriptor.dup(descriptors[0]);
        int fd = received.getFd();
        long inode = nativeInode(fd);
        System.out.println("probe: header inode=" + header.inode + " fd_inode=" + inode
                + " size=" + header.width + "x" + header.height + " stride_px=" + header.stride);
        if (header.inode != inode)
            throw new IllegalStateException("the received dma-buf is not the one the producer announced");
        if (header.role != ROLE_EXPORT) throw new IllegalStateException("wrong role");
        // The import-copy fallback needs an Android buffer of its own to copy into;
        // the direct path ignores it, so it is closed again in that case.
        long[] target = nativeAllocate(header.width, header.height);
        if (target == null || target[0] == 0) throw new IllegalStateException("cannot allocate the target");
        long[] display = nativeExportDisplay(fd, header.width, header.height, header.stride, target[0]);
        if (display == null || display[0] == 0) throw new IllegalStateException("no displayable buffer");
        String path = display[1] == 1 ? "direct" : "import-copy";
        System.out.println("probe: display path=" + path);
        if (display[1] == 1) {
            Object unused = wrapHardwareBuffer(target[0]);
            unused.getClass().getMethod("close").invoke(unused);
        }
        // The buffer is shown while the run script captures; the producer is released
        // when the hold ends, so its memory is alive for the whole capture.
        show(display[0], header.width, header.height, marker, path, hold);
        OutputStream out = peer.getOutputStream();
        out.write('k');
        out.flush();
        peer.close();
        server.close();
        int status = nativeWaitProducer(pid);
        System.out.println("probe: producer exit=" + status);
        if (status != 0) throw new IllegalStateException("the producer failed");
        received.close();
        System.out.println("probe: ok path=" + path);
    }

    private static void importBuffer(String rootfs, String socket, String marker, int hold)
            throws Exception {
        long[] allocated = nativeAllocate(SIZE, SIZE);
        if (allocated == null || allocated[0] == 0) throw new IllegalStateException("cannot allocate");
        long pointer = allocated[0];
        int fd = (int) allocated[1];
        int stride = (int) allocated[2];
        Header header = new Header();
        header.role = ROLE_IMPORT;
        header.width = SIZE;
        header.height = SIZE;
        header.format = 1;
        header.stride = stride;
        header.bpp = 4;
        header.inode = nativeInode(fd);
        System.out.println("probe: allocated inode=" + header.inode + " stride_px=" + stride);
        LocalServerSocket server = listen(socket);
        int pid = nativeStartProducer(rootfs, socket, "import");
        if (pid < 0) throw new IllegalStateException("cannot start the producer");
        LocalSocket peer = server.accept();
        ParcelFileDescriptor sent = ParcelFileDescriptor.adoptFd(fd);
        peer.setFileDescriptorsForSend(new FileDescriptor[] {sent.getFileDescriptor()});
        OutputStream out = peer.getOutputStream();
        out.write(header.toBytes());
        out.flush();
        int ack = peer.getInputStream().read();
        if (ack != 'a') throw new IllegalStateException("the producer did not render");
        int check = nativeCheckBuffer(pointer, SIZE, SIZE);
        if (check != 1) throw new IllegalStateException("the chroot pattern is not in the buffer");
        show(pointer, SIZE, SIZE, marker, "shared-alloc", hold);
        int status = nativeWaitProducer(pid);
        System.out.println("probe: producer exit=" + status);
        peer.close();
        server.close();
        sent.close();
        if (status != 0) throw new IllegalStateException("the producer failed");
        System.out.println("probe: ok path=shared-alloc");
    }

    // Self-test of the display half alone: an Android buffer, filled by the CPU,
    // shown on a SurfaceFlinger layer. It proves the layer, the capture and the
    // checker without the chroot, and isolates a failure of the buffer path.
    private static void ahb(String marker, int hold) throws Exception {
        long[] allocated = nativeAllocate(SIZE, SIZE);
        if (allocated == null || allocated[0] == 0)
            throw new IllegalStateException("cannot allocate the Android buffer");
        long pointer = allocated[0];
        if (nativeFillBuffer(pointer, SIZE, SIZE) != 1)
            throw new IllegalStateException("cannot fill the Android buffer");
        show(pointer, SIZE, SIZE, marker, "gralloc-ahb", hold);
        System.out.println("probe: ok path=gralloc-ahb");
    }

    // A dma-buf made outside gralloc, filled by the CPU, shown through the same
    // two paths as a chroot buffer. It answers the display question alone: is a
    // foreign dma-buf accepted directly, or only after a copy?
    private static void foreign(String marker, int hold) throws Exception {
        long[] buffer = nativeForeignBuffer(SIZE, SIZE);
        if (buffer == null || buffer[0] < 0) throw new IllegalStateException("cannot make the dma-buf");
        int fd = (int) buffer[0];
        int stride = (int) buffer[1];
        long[] target = nativeAllocate(SIZE, SIZE);
        if (target == null || target[0] == 0) throw new IllegalStateException("cannot allocate the target");
        long[] display = nativeExportDisplay(fd, SIZE, SIZE, stride, target[0]);
        if (display == null || display[0] == 0) throw new IllegalStateException("no displayable buffer");
        String path = display[1] == 1 ? "direct" : "import-copy";
        System.out.println("probe: display path=" + path + " (foreign dma-buf)");
        // The copy is a path of its own: check the target really holds the
        // pattern before blaming the display for a black layer.
        System.out.println("probe: target pixels " + (nativeCheckBuffer(target[0], SIZE, SIZE) == 1
                ? "match" : "DO NOT match"));
        show(display[0], SIZE, SIZE, marker, path, hold);
        System.out.println("probe: ok path=" + path + " source=foreign");
    }

    public static void main(String[] args) throws Exception {
        String mode = "api";
        String rootfs = null;
        java.util.List<String> program = new java.util.ArrayList<String>();
        String socket = "l2-zerocopy-probe";
        String marker = null;
        int hold = 8;
        boolean afterSeparator = false;
        for (String argument : args) {
            if (afterSeparator) {
                program.add(argument);
            } else if (argument.equals("--")) {
                afterSeparator = true;
            } else if (argument.startsWith("--mode=")) mode = argument.substring(7);
            else if (argument.startsWith("--rootfs=")) rootfs = argument.substring(9);
            else if (argument.startsWith("--socket=")) socket = argument.substring(9);
            else if (argument.startsWith("--marker=")) marker = argument.substring(9);
            else if (argument.startsWith("--hold=")) hold = Integer.parseInt(argument.substring(7));
            else throw new IllegalArgumentException("unknown argument " + argument);
        }
        System.out.println("probe: start mode=" + mode + " socket=" + socket);
        if (mode.equals("api")) {
            System.out.println("probe: " + nativeExtensions());
            return;
        }
        if (mode.equals("ahb")) {
            ahb(marker, hold);
            return;
        }
        if (mode.equals("foreign")) {
            foreign(marker, hold);
            return;
        }
        if (mode.equals("run")) {
            // --rootfs=... -- <program> [arguments...]: setup inside the rootfs.
            if (rootfs == null || program.isEmpty())
                throw new IllegalArgumentException("--rootfs and a program after -- are required");
            int pid = nativeRunInChroot(rootfs, program.toArray(new String[0]));
            if (pid < 0) throw new IllegalStateException("cannot start the chroot program");
            int status = nativeWaitProducer(pid);
            System.out.println("probe: chroot exit=" + status);
            if (status != 0) System.exit(status);
            return;
        }
        if (rootfs == null) throw new IllegalArgumentException("--rootfs is required");
        if (mode.equals("export")) export(rootfs, socket, marker, hold);
        else if (mode.equals("import")) importBuffer(rootfs, socket, marker, hold);
        else throw new IllegalArgumentException("unknown mode " + mode);
    }
}
