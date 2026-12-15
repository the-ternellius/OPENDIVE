#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

/// Runs `block` and returns the Objective-C exception it raised, or nil. Swift cannot catch NSException: AVAudioEngine
/// raises them (not Swift errors) for a bad format or a vanished device, and an uncaught one ends the app.
NSException *_Nullable ODCatchException(NS_NOESCAPE void (^block)(void));

NS_ASSUME_NONNULL_END
