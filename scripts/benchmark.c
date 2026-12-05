#include <CommonCrypto/CommonDigest.h>
#include <curl/curl.h>
#include <inttypes.h>
#include <libproc.h>
#include <mach/mach_time.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>

/* Each thread reuses one HTTP/1.1 connection and always reads the entire body. */
typedef struct {
    uint64_t bytes;
    const unsigned char *reference;
    uint64_t reference_size;
    bool matches;
    int encoding;                         /* 0 absent, 1 gzip, 2 other */
} Body;

typedef struct {
    const char *uri;
    uint64_t elapsed_ns;
    uint64_t bytes;
    long status;
    long new_connections;
    CURLcode curl_code;
    int encoding;
    bool ok;
    bool payload_matches;
} Sample;

typedef struct {
    int concurrency;
    int warmup;
    int requests;
    int playlist_size;
    int server_pid;
    bool is_zip;
    uint64_t zip_bytes;
    unsigned char *zip_data;
    char **uris;
    char **urls;

    pthread_mutex_t lock;
    pthread_cond_t changed;
    bool measure;
    int warmed;
    int finished;
} Run;

typedef struct {
    Run *run;
    int index;
    CURL *curl;
    Body body;
    Sample *samples;
    int warmup_errors;
    int completed;
    int formal_errors;
    long new_connections;
    uint64_t cpu_ns;
    uint64_t wall_ns;
} Client;

static void system_error(const char *message) {
    perror(message);
    exit(EXIT_FAILURE);
}

static void *allocate(size_t count, size_t bytes) {
    void *ptr = calloc(count, bytes);
    if (ptr == NULL) system_error("calloc");
    return ptr;
}

static uint64_t timestamp(clockid_t clock_id) {
    struct timespec now;
    if (clock_gettime(clock_id, &now) != 0) system_error("clock_gettime");
    return (uint64_t)now.tv_sec * 1000000000 + (uint64_t)now.tv_nsec;
}

static size_t receive_body(char *data, size_t size, size_t items, void *context) {
    Body *body = context;
    size_t length = size * items;
    if (body->reference && body->matches) {
        body->matches = body->bytes <= body->reference_size &&
                        length <= body->reference_size - body->bytes &&
                        memcmp(body->reference + body->bytes, data, length) == 0;
    }
    body->bytes += length;
    return length;
}

static size_t receive_header(char *data, size_t size, size_t items, void *context) {
    Body *body = context;
    size_t length = size * items;
    const char prefix[] = "Content-Encoding:";
    if (length >= sizeof(prefix) - 1 &&
        strncasecmp(data, prefix, sizeof(prefix) - 1) == 0) {
        const char *value = data + sizeof(prefix) - 1;
        const char *end = data + length;
        while (value < end && (*value == ' ' || *value == '\t')) value++;
        while (end > value && strchr(" \t\r\n", end[-1]) != NULL) end--;
        body->encoding = end - value == 4 && strncasecmp(value, "gzip", 4) == 0 ? 1 : 2;
    }
    return length;
}

static void fetch(Client *client, int position, Sample *result) {
    Run *run = client->run;
    Body *body = &client->body;
    body->bytes = 0;
    body->encoding = 0;
    body->matches = true;

    curl_easy_setopt(client->curl, CURLOPT_URL, run->urls[position]);
    uint64_t started = timestamp(CLOCK_MONOTONIC);
    result->curl_code = curl_easy_perform(client->curl);
    result->elapsed_ns = timestamp(CLOCK_MONOTONIC) - started;

    curl_easy_getinfo(client->curl, CURLINFO_RESPONSE_CODE, &result->status);
    curl_easy_getinfo(client->curl, CURLINFO_NUM_CONNECTS, &result->new_connections);
    result->uri = run->uris[position];
    result->bytes = body->bytes;
    result->encoding = body->encoding;
    result->ok = result->curl_code == CURLE_OK && result->status == 200 &&
                 result->bytes > 0 && result->encoding == (run->is_zip ? 0 : 1);
    if (run->is_zip) {
        result->payload_matches = body->matches && body->bytes == run->zip_bytes;
        result->ok = result->ok && result->payload_matches;
    }
}

static void *run_client(void *argument) {
    Client *client = argument;
    Run *run = client->run;
    int offset = client->index * 3;
    for (int i = 0; i < run->warmup; i++) {
        Sample sample = {0};
        fetch(client, (offset + i) % run->playlist_size, &sample);
        if (!sample.ok) client->warmup_errors++;
    }

    pthread_mutex_lock(&run->lock);
    run->warmed++;
    pthread_cond_broadcast(&run->changed);
    while (!run->measure) pthread_cond_wait(&run->changed, &run->lock);
    pthread_mutex_unlock(&run->lock);

    uint64_t started = timestamp(CLOCK_MONOTONIC);
    uint64_t cpu_start = timestamp(CLOCK_THREAD_CPUTIME_ID);
    for (int i = 0; i < run->requests && client->warmup_errors == 0; i++) {
        fetch(client, (offset + i) % run->playlist_size, &client->samples[i]);
        client->completed++;
        client->formal_errors += !client->samples[i].ok;
        client->new_connections += client->samples[i].new_connections;
        /* Preserve completed evidence and stop a failed condition promptly. */
        if (!client->samples[i].ok || client->samples[i].new_connections != 0) break;
    }
    client->cpu_ns = timestamp(CLOCK_THREAD_CPUTIME_ID) - cpu_start;
    client->wall_ns = timestamp(CLOCK_MONOTONIC) - started;

    pthread_mutex_lock(&run->lock);
    run->finished++;
    pthread_cond_broadcast(&run->changed);
    pthread_mutex_unlock(&run->lock);
    return NULL;
}

static struct rusage_info_v0 server_cpu(int pid) {
    struct rusage_info_v0 times;
    if (proc_pid_rusage(pid, RUSAGE_INFO_V0, (rusage_info_t *)&times) != 0) {
        system_error("proc_pid_rusage (nginx worker)");
    }
    return times;
}

static double seconds(struct timeval tv) {
    return (double)tv.tv_sec + (double)tv.tv_usec / 1e6;
}

static mach_timebase_info_data_t timebase(void) {
    mach_timebase_info_data_t base;
    if (mach_timebase_info(&base) != KERN_SUCCESS || base.denom == 0) {
        fputs("mach_timebase_info failed\n", stderr);
        exit(EXIT_FAILURE);
    }
    return base;
}

static uint64_t ticks_to_ns(uint64_t ticks, mach_timebase_info_data_t base) {
    // Convert absolute Mach ticks returned by proc_pid_rusage on Darwin.
    return (uint64_t)((double)ticks * base.numer / base.denom);
}

static int check_cpu_clock(void) {
    mach_timebase_info_data_t base = timebase();
    struct rusage before, after;
    if (getrusage(RUSAGE_SELF, &before) != 0) system_error("getrusage");
    struct rusage_info_v0 first = server_cpu(getpid());
    uint64_t started = timestamp(CLOCK_THREAD_CPUTIME_ID);
    while (timestamp(CLOCK_THREAD_CPUTIME_ID) - started < 200000000) { }
    struct rusage_info_v0 last = server_cpu(getpid());
    if (getrusage(RUSAGE_SELF, &after) != 0) system_error("getrusage");
    uint64_t ticks = last.ri_user_time - first.ri_user_time +
                     last.ri_system_time - first.ri_system_time;
    double converted = (double)ticks_to_ns(ticks, base) / 1e9;
    double getrusage_s = seconds(after.ru_utime) - seconds(before.ru_utime) +
                         seconds(after.ru_stime) - seconds(before.ru_stime);
    printf("{\"timebase_numerator\": %u, \"timebase_denominator\": %u, "
           "\"raw_ticks\": %" PRIu64 ", \"converted_s\": %.6f, \"getrusage_s\": %.6f}\n",
           base.numer, base.denom, ticks, converted, getrusage_s);
    double difference = converted - getrusage_s;
    return difference > -0.005 && difference < 0.005 ? 0 : EXIT_FAILURE;
}

static void read_zip_reference(Run *run, const char *path, const char *sha256) {
    FILE *source = fopen(path, "rb");
    if (source == NULL) system_error("opening ZIP reference");
    run->zip_data = allocate((size_t)run->zip_bytes, 1);
    bool exact_size = fread(run->zip_data, 1, (size_t)run->zip_bytes, source) == run->zip_bytes &&
                      fgetc(source) == EOF && !ferror(source);
    fclose(source);
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(run->zip_data, (CC_LONG)run->zip_bytes, digest);
    char hex[2 * sizeof(digest) + 1];
    for (size_t i = 0; i < sizeof(digest); i++) {
        snprintf(hex + 2 * i, 3, "%02x", (unsigned)digest[i]);
    }
    if (!exact_size || strcmp(hex, sha256) != 0) {
        fputs("ZIP reference size or SHA-256 mismatched\n", stderr);
        exit(EXIT_FAILURE);
    }
}

static void attach_curl(Client *client) {
    CURL *curl = curl_easy_init();
    if (curl == NULL) {
        fputs("curl_easy_init failed\n", stderr);
        exit(EXIT_FAILURE);
    }
    client->curl = curl;
    curl_easy_setopt(curl, CURLOPT_HTTP_VERSION, CURL_HTTP_VERSION_1_1);
    curl_easy_setopt(curl, CURLOPT_ACCEPT_ENCODING, "gzip");
    curl_easy_setopt(curl, CURLOPT_HTTP_CONTENT_DECODING, 0L);
    curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(curl, CURLOPT_NOPROXY, "*");
    curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT_MS, 2000L);
    curl_easy_setopt(curl, CURLOPT_TIMEOUT_MS, 20000L);
    curl_easy_setopt(curl, CURLOPT_TCP_NODELAY, 1L);
    curl_easy_setopt(curl, CURLOPT_MAXCONNECTS, 1L);
    curl_easy_setopt(curl, CURLOPT_BUFFERSIZE, 256L * 1024);
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, receive_body);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA, &client->body);
    curl_easy_setopt(curl, CURLOPT_HEADERFUNCTION, receive_header);
    curl_easy_setopt(curl, CURLOPT_HEADERDATA, &client->body);
}

static void save_samples(const Run *run, const Client *clients, const char *path) {
    FILE *output = fopen(path, "w");
    if (output == NULL) system_error("writing samples");
    fputs("thread,sequence,uri,http_status,curl_code,elapsed_ns,body_bytes,"
          "new_connections,encoding,payload_matches_reference,ok\n", output);
    const char *encodings[] = {"identity", "gzip", "other"};
    for (int i = 0; i < run->concurrency; i++) {
        for (int j = 0; j < clients[i].completed; j++) {
            const Sample *r = &clients[i].samples[j];
            fprintf(output, "%d,%d,%s,%ld,%d,%" PRIu64 ",%" PRIu64 ",%ld,%s,%s,%d\n",
                    i + 1, j + 1, r->uri, r->status, r->curl_code, r->elapsed_ns, r->bytes,
                    r->new_connections, encodings[r->encoding],
                    run->is_zip ? (r->payload_matches ? "1" : "0") : "", r->ok);
        }
    }
    if (ferror(output) || fclose(output) != 0) system_error("writing samples");
}

int main(int argc, char **argv) {
    if (argc == 2 && strcmp(argv[1], "--version") == 0) {
        puts(curl_version());
        return 0;
    }
    if (argc == 2 && strcmp(argv[1], "--check-cpu-clock") == 0) return check_cpu_clock();
    if (argc < 12 || (strcmp(argv[1], "html") != 0 && strcmp(argv[1], "zip") != 0)) {
        fputs("Usage: benchmark html|zip BASE_URL SERVER_PID THREADS WARMUP COUNT "
              "SAMPLES_CSV ZIP_BYTES ZIP_FILE ZIP_SHA256 PATH ...\n", stderr);
        return 2;
    }
    Run run = {
        .is_zip = strcmp(argv[1], "zip") == 0,
        .server_pid = atoi(argv[3]),
        .concurrency = atoi(argv[4]),
        .warmup = atoi(argv[5]),
        .requests = atoi(argv[6]),
        .zip_bytes = strtoull(argv[8], NULL, 10),
        .playlist_size = argc - 11,
        .uris = argv + 11,
        .lock = PTHREAD_MUTEX_INITIALIZER,
        .changed = PTHREAD_COND_INITIALIZER,
    };
    if (run.server_pid <= 0 || run.concurrency <= 0 || run.warmup <= 0 || run.requests <= 0 ||
        run.zip_bytes == 0 || run.zip_bytes > UINT32_MAX ||
        strlen(argv[10]) != CC_SHA256_DIGEST_LENGTH * 2) {
        fputs("Invalid benchmark arguments\n", stderr);
        return 2;
    }
    mach_timebase_info_data_t base = timebase();
    if (run.is_zip) read_zip_reference(&run, argv[9], argv[10]);
    if (curl_global_init(CURL_GLOBAL_DEFAULT) != CURLE_OK) return EXIT_FAILURE;
    run.urls = allocate((size_t)run.playlist_size, sizeof(char *));
    for (int i = 0; i < run.playlist_size; i++) {
        size_t length = strlen(argv[2]) + strlen(run.uris[i]) + 1;
        run.urls[i] = allocate(length, 1);
        snprintf(run.urls[i], length, "%s%s", argv[2], run.uris[i]);
    }
    Client *clients = allocate((size_t)run.concurrency, sizeof(Client));
    pthread_t *threads = allocate((size_t)run.concurrency, sizeof(pthread_t));
    for (int i = 0; i < run.concurrency; i++) {
        Client *client = &clients[i];
        client->run = &run;
        client->index = i;
        client->body.reference = run.zip_data;
        client->body.reference_size = run.zip_bytes;
        client->samples = allocate((size_t)run.requests, sizeof(Sample));
        attach_curl(client);
        int error = pthread_create(&threads[i], NULL, run_client, client);
        if (error != 0) {
            fprintf(stderr, "pthread_create: %s\n", strerror(error));
            return EXIT_FAILURE;
        }
    }

    pthread_mutex_lock(&run.lock);
    while (run.warmed != run.concurrency) pthread_cond_wait(&run.changed, &run.lock);
    struct rusage_info_v0 server_start = server_cpu(run.server_pid);
    struct rusage client_start, client_end;
    if (getrusage(RUSAGE_SELF, &client_start) != 0) system_error("getrusage");
    uint64_t started = timestamp(CLOCK_MONOTONIC);
    run.measure = true;
    pthread_cond_broadcast(&run.changed);
    while (run.finished != run.concurrency) pthread_cond_wait(&run.changed, &run.lock);
    uint64_t wall = timestamp(CLOCK_MONOTONIC) - started;
    if (getrusage(RUSAGE_SELF, &client_end) != 0) system_error("getrusage");
    struct rusage_info_v0 server_end = server_cpu(run.server_pid);
    pthread_mutex_unlock(&run.lock);

    save_samples(&run, clients, argv[7]);
    printf("{\n  \"wall_ns\": %" PRIu64 ",\n", wall);
    uint64_t user_ticks = server_end.ri_user_time - server_start.ri_user_time;
    uint64_t system_ticks = server_end.ri_system_time - server_start.ri_system_time;
    printf("  \"server_user_mach_ticks\": %" PRIu64 ",\n", user_ticks);
    printf("  \"server_sys_mach_ticks\": %" PRIu64 ",\n", system_ticks);
    printf("  \"server_user_ns\": %" PRIu64 ",\n", ticks_to_ns(user_ticks, base));
    printf("  \"server_sys_ns\": %" PRIu64 ",\n", ticks_to_ns(system_ticks, base));
    printf("  \"client_user_s\": %.6f,\n", seconds(client_end.ru_utime) - seconds(client_start.ru_utime));
    printf("  \"client_sys_s\": %.6f,\n  \"threads\": [\n",
           seconds(client_end.ru_stime) - seconds(client_start.ru_stime));
    int failed = 0;
    for (int i = 0; i < run.concurrency; i++) {
        Client *client = &clients[i];
        failed |= client->warmup_errors || client->formal_errors || client->new_connections ||
                  client->completed != run.requests;
        pthread_join(threads[i], NULL);
        if (client->warmup_errors || client->formal_errors || client->new_connections) {
            fprintf(stderr, "thread %d: warmup_errors=%d formal_errors=%d new_connections=%ld completed=%d/%d\n",
                    i + 1, client->warmup_errors, client->formal_errors, client->new_connections,
                    client->completed, run.requests);
        }
        printf("    {\"thread\": %d, \"warmup_errors\": %d, \"cpu_ns\": %" PRIu64
               ", \"wall_ns\": %" PRIu64 "}%s\n", i + 1, client->warmup_errors,
               client->cpu_ns, client->wall_ns, i + 1 < run.concurrency ? "," : "");
        curl_easy_cleanup(client->curl);
        free(client->samples);
    }
    puts("  ]\n}");
    for (int i = 0; i < run.playlist_size; i++) free(run.urls[i]);
    free(run.urls);
    free(run.zip_data);
    free(clients);
    free(threads);
    curl_global_cleanup();
    return failed ? EXIT_FAILURE : 0;
}
