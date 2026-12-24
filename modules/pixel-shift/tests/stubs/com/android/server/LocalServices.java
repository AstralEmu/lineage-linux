// SPDX-License-Identifier: Apache-2.0
package com.android.server;

import java.util.HashMap;
import java.util.Map;

public final class LocalServices {
    private static final Map<Class<?>, Object> SERVICES = new HashMap<>();

    public static <T> void addService(Class<T> type, T service) {
        SERVICES.put(type, service);
    }

    public static <T> T getService(Class<T> type) {
        return type.cast(SERVICES.get(type));
    }
}
