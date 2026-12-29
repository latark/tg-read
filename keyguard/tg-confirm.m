/*
 * tg-confirm — окно «подтвердите действие» для процесса tg-read (режимы write и full).
 *
 * Показывает окно macOS (Touch ID или пароль входа) с текстом из stdin и отвечает кодом выхода: 0 — человек подтвердил,
 * 1 — отказался или не ответил за минуту, 2 — спросить нельзя (нет сеанса с экраном, нет пароля, пустой или слишком длинный текст).
 * Длинный — больше 512 знаков (единиц UTF-16): остальное macOS молча отрезает, и человек подтвердил бы то, чего не видит. Обычно такой
 * текст отклоняет ещё tg_access.py (WINDOW_MAX); здесь — вторая преграда, окно не появляется.
 * Фразу строит macOS: «Приложение «tg-confirm» пытается <текст>.» — поэтому текст начинается с глагола.
 * Решение принимает не эта программа, а LocalAuthentication: подделать «да» нажатием клавиш без пароля или пальца нельзя.
 *
 * Запускает её только tg_readd.py; ни ключа, ни сокета, ни данных Telegram, кроме текста вопроса, у неё нет. Текст — через stdin,
 * а не аргументом: аргументы любой программы видны всем в ps.
 *
 * Сборка и подпись — install/install.py: ad hoc, hardened runtime, как у хранителя.
 */
#import <Foundation/Foundation.h>
#import <LocalAuthentication/LocalAuthentication.h>
#include <unistd.h>

enum { ANSWER_YES = 0, ANSWER_NO = 1, ANSWER_UNAVAILABLE = 2, WAIT_SECONDS = 60 };
// SHOWN_MAX — единиц UTF-16 в окне; TEXT_MAX — столько же в байтах UTF-8 (не больше трёх на единицу)
enum { SHOWN_MAX = 512, TEXT_MAX = SHOWN_MAX * 3 };

static NSString *readQuestion(void) {
    NSMutableData *data = [NSMutableData data];
    char buffer[1024];
    ssize_t n;
    while ((n = read(STDIN_FILENO, buffer, sizeof buffer)) > 0) {
        [data appendBytes:buffer length:(NSUInteger)n];
        if (data.length > TEXT_MAX) return nil;
    }
    if (n < 0) return nil;
    NSString *text = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
    return [text stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
}

static int answerFor(NSError *error) {
    if (![error.domain isEqualToString:LAErrorDomain]) return ANSWER_UNAVAILABLE;
    switch (error.code) {
        case LAErrorUserCancel:
        case LAErrorAuthenticationFailed:
        case LAErrorAppCancel:
            return ANSWER_NO;
        default:  // экран заблокирован, сеанс без окон, пароль не задан
            return ANSWER_UNAVAILABLE;
    }
}

int main(void) {
    @autoreleasepool {
        NSString *question = readQuestion();
        if (question.length == 0 || question.length > SHOWN_MAX) return ANSWER_UNAVAILABLE;
        LAContext *context = [[LAContext alloc] init];
        context.touchIDAuthenticationAllowableReuseDuration = 0;  // недавняя разблокировка Mac пальцем — не согласие на это действие
        NSError *error = nil;
        if (![context canEvaluatePolicy:LAPolicyDeviceOwnerAuthentication error:&error]) return ANSWER_UNAVAILABLE;
        __block int answer = ANSWER_NO;
        dispatch_semaphore_t done = dispatch_semaphore_create(0);
        [context evaluatePolicy:LAPolicyDeviceOwnerAuthentication
                localizedReason:question
                          reply:^(BOOL success, NSError *failure) {
                            answer = success ? ANSWER_YES : answerFor(failure);
                            dispatch_semaphore_signal(done);
                          }];
        if (dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, (int64_t)WAIT_SECONDS * NSEC_PER_SEC)) != 0) {
            [context invalidate];  // закрывает окно
            return ANSWER_NO;
        }
        return answer;
    }
}
