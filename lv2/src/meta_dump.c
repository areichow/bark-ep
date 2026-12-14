/* SPDX-License-Identifier: GPL-3.0-only */
/* Metadata dumper for lv2/build.py: outputs JSON describing all FRP_PARAMS, FRP_TEXT, and factory presets. */
#define main host_main_unused
#include "../../firmware/src/bark-ep.c"
#undef main
#include "../../move/move_presets.h"
#include "../../plugin/gen/params_map.h"

static void put_json_str(const char *s)
{
    putchar('"');
    for (; s && *s; s++) {
        unsigned char c = (unsigned char)*s;
        if (c == '"' || c == '\\')
            printf("\\%c", c);
        else if (c < 0x20u)
            printf("\\u%04x", c);
        else
            putchar(c);
    }
    putchar('"');
}

int main(void)
{
    printf("{\n  \"n_app\": %u,\n  \"n_param\": %u,\n  \"params\": [\n",
           (unsigned)FRP_NPARAM_APP, (unsigned)FRP_NPARAM);
    for (uint32_t i = 0; i < FRP_NPARAM; i++) {
        const frp_param_t *d = &FRP_PARAMS[i];
        printf("    {\"index\": %u, \"id\": %u, \"name\": ", (unsigned)i, (unsigned)d->id);
        put_json_str(d->name);
        printf(", \"group\": ");
        put_json_str(d->module);
        printf(", \"hi\": %u, \"def\": %u, \"cc\": %u, \"stepped\": %u, \"texts\": [",
               (unsigned)d->hi, (unsigned)d->def, (unsigned)d->cc, (unsigned)d->stepped);
        for (uint32_t v = 0; v <= d->hi; v++) {
            if (v) printf(", ");
            put_json_str(FRP_TEXT[d->text0 + v]);
        }
        printf("]}%s\n", i + 1u < FRP_NPARAM ? "," : "");
    }
    printf("  ],\n  \"presets\": [\n");
    uint32_t n_fact = PR_NF + MB_PX_N;
    for (uint32_t i = 0; i < n_fact; i++) {
        const char *raw_nm = i < PR_NF ? PR_FNAME[i] : MB_PX_NAME[i - PR_NF];
        char nm[64];
        size_t len = strlen(raw_nm);
        if (len >= sizeof(nm)) len = sizeof(nm) - 1u;
        memcpy(nm, raw_nm, len);
        while (len > 0 && nm[len - 1u] == ' ') len--;
        nm[len] = 0;

        char tag[16];
        if (i + 1u == PR_NF)
            snprintf(tag, sizeof(tag), "F99");
        else
            snprintf(tag, sizeof(tag), "F%02u", (unsigned)(i + 1u));

        char label[96];
        snprintf(label, sizeof(label), "%s %s", tag, nm);

        uint8_t vals[P_COUNT];
        if (i < PR_NF) {
            preset_values(i, vals);
        } else {
            for (uint32_t k = 0; k < P_COUNT; k++)
                vals[k] = PARAMS[k].def;
            const uint8_t *d = MB_PX_DATA[i - PR_NF];
            for (uint32_t k = 0; k + 1u < MB_PX_REC && d[k] != 0xFFu; k += 2u) {
                if (d[k] < P_COUNT && d[k + 1u] <= PARAMS[d[k]].hi)
                    vals[d[k]] = d[k + 1u];
            }
        }

        printf("    {\"index\": %u, \"tag\": ", (unsigned)i);
        put_json_str(tag);
        printf(", \"name\": ");
        put_json_str(nm);
        printf(", \"label\": ");
        put_json_str(label);
        printf(", \"values\": [");
        for (uint32_t k = 0; k < P_COUNT; k++)
            printf("%s%u", k ? ", " : "", (unsigned)vals[k]);
        printf("]}%s\n", i + 1u < n_fact ? "," : "");
    }
    printf("  ]\n}\n");
    return 0;
}
