// MLX (linked statically) refers to two Metal error domains that the iOS 27.3 simulator SDK's Metal does not
// export, so the simulator build fails to link. The device SDK exports both; this file is empty there.
#include <TargetConditionals.h>
#if TARGET_OS_SIMULATOR
#include <CoreFoundation/CoreFoundation.h>
const CFStringRef MTLIOErrorDomain = CFSTR("MTLIOErrorDomain");
const CFStringRef MTLTensorDomain = CFSTR("MTLTensorDomain");
#endif
