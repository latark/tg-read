/*
 * acl-probe — проба для install/acl-test.sh: читает запись из ВРЕМЕННОЙ связки так же, как хранитель (SecItemCopyMatching).
 *   acl-probe СВЯЗКА СЛУЖБА УЧЁТКА [--ui]
 * Без --ui окна запрещены (как у хранителя): чтение либо проходит, либо падает с OSStatus. С --ui окно разрешено —
 * так проверяется, что доверенному оно не нужно, а чужому показывается. Ключ не печатает: только длину.
 * Эта проба в боевой установке не используется и к записи tg-read не подключается.
 */
#include <CoreFoundation/CoreFoundation.h>
#include <Security/Security.h>
#include <stdio.h>
#include <string.h>

int main(int argc, char **argv) {
    if (argc < 4) { fprintf(stderr, "usage: acl-probe KEYCHAIN SERVICE ACCOUNT [--ui]\n"); return 64; }
    int ui = argc > 4 && strcmp(argv[4], "--ui") == 0;
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
    SecKeychainSetUserInteractionAllowed(ui);
    SecKeychainRef kc = NULL;
    if (SecKeychainOpen(argv[1], &kc) != errSecSuccess || !kc) { fprintf(stderr, "связка не открылась\n"); return 65; }
#pragma clang diagnostic pop
    CFStringRef service = CFStringCreateWithCString(NULL, argv[2], kCFStringEncodingUTF8);
    CFStringRef account = CFStringCreateWithCString(NULL, argv[3], kCFStringEncodingUTF8);
    const void *list[] = {kc};
    CFArrayRef search = CFArrayCreate(NULL, list, 1, &kCFTypeArrayCallBacks);
    const void *keys[] = {kSecClass, kSecAttrService, kSecAttrAccount, kSecReturnData, kSecMatchLimit, kSecMatchSearchList};
    const void *vals[] = {kSecClassGenericPassword, service, account, kCFBooleanTrue, kSecMatchLimitOne, search};
    CFDictionaryRef query = CFDictionaryCreate(NULL, keys, vals, 6, &kCFTypeDictionaryKeyCallBacks,
                                               &kCFTypeDictionaryValueCallBacks);
    CFTypeRef result = NULL;
    OSStatus st = SecItemCopyMatching(query, &result);
    if (st == errSecSuccess && result && CFGetTypeID(result) == CFDataGetTypeID()) {
        printf("OK: прочитано %ld байт\n", (long)CFDataGetLength((CFDataRef)result));
        return 0;
    }
    printf("ОТКАЗ: OSStatus %d\n", (int)st);
    return 3;
}
