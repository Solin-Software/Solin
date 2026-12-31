/* SPDX-License-Identifier: GPL-3.0-or-later */
#include <obs-module.h>
#include <util/platform.h>
#include <util/windows/win-version.h>
#include "compat-helpers.h"

OBS_DECLARE_MODULE()
OBS_MODULE_USE_DEFAULT_LOCALE("solin-window-capture", "en-US")

extern struct obs_source_info window_capture_info;
bool graphics_uses_d3d11;
bool wgc_supported;

/* The upstream properties callbacks accept a missing compatibility advisory.
 * Keep that path independent of OBS Studio's config and update service. */
struct compat_result *check_compatibility(const char *title, const char *class_name,
                                          const char *exe, enum source_type type)
{
    UNUSED_PARAMETER(title);
    UNUSED_PARAMETER(class_name);
    UNUSED_PARAMETER(exe);
    UNUSED_PARAMETER(type);
    return NULL;
}

void compat_result_free(struct compat_result *result)
{
    UNUSED_PARAMETER(result);
}

bool obs_module_load(void)
{
    if (obs_get_version() != LIBOBS_API_VER)
        return false;

    /* Property discovery can run without a video device. */
    struct obs_video_info video;
    if (obs_get_video_info(&video)) {
        obs_enter_graphics();
        graphics_uses_d3d11 = gs_get_device_type() == GS_DEVICE_DIRECT3D_11;
        obs_leave_graphics();
    }

    if (graphics_uses_d3d11) {
        struct win_version_info version;
        const struct win_version_info win1903 = {.major = 10, .build = 18362};
        get_win_ver(&version);
        if (win_version_compare(&version, &win1903) >= 0) {
            void *winrt = os_dlopen("libobs-winrt");
            wgc_supported = winrt != NULL;
            if (winrt)
                os_dlclose(winrt);
        }
    }

    obs_register_source(&window_capture_info);
    return true;
}
